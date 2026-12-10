from collections import defaultdict

from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.authentication.models import Student, PsychologicalState, PsychologicalStateTemplates
from apps.home.models import (
    AcademicYear, ClassGroup, SubjectOffering, TeachingAssignment, Enrollment,
    QuarterGrade,
)
from apps.home.services import build_student_overview, get_students_for_role
from core.permissions import (
    can_access_student, can_view_student, can_view_student_overview,
    IsPsychologist, CanModifyStudent, is_admin_role,
)
from core.pagination import StudentListPagination
from core.error_messages import NO_ACCESS_STUDENT, STUDENT_NOT_FOUND

from apps.home.api.permissions import (
    IsTeacherAdminOrSupervisor, IsStudent,
)
from apps.home.api.serializers import (
    AdminStudentListSerializer,
    StudentListSerializer,
    StudentDetailSerializer,
    StudentProfileUpdateSerializer,
    PsychologicalStateCreateSerializer,
    PsychologicalStateTemplateSerializer,
    StudentMySubjectSerializer,
    StudentMyTeacherSerializer,
    StudentClassmateSerializer,
    StudentOverviewQuerySerializer,
    psychological_state_record,
)


class StudentListAPIView(ListAPIView):
    serializer_class = StudentListSerializer
    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.request.user.is_authenticated and is_admin_role(self.request.user):
            return AdminStudentListSerializer
        return super().get_serializer_class()

    def get_queryset(self):
        return get_students_for_role(
            self.request.user,
            year_id=self.request.query_params.get('year'),
            class_group_id=self.request.query_params.get('class_group'),
        )


class StudentDetailAPIView(RetrieveAPIView):
    serializer_class = StudentDetailSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = 'user_id'
    lookup_url_kwarg = 'pk'

    def get_queryset(self):
        return Student.objects.select_related('user').prefetch_related('parent__user')

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if not can_view_student(request.user, obj):
            self.permission_denied(request, message=(
                NO_ACCESS_STUDENT
            ))


class StudentOverviewAPIView(APIView):
    """
    GET students/<user_id>/overview/?quarter=N — one student's quarter at a
    glance, with the flags that need attention (spec 0019). Narrower than the
    detail view: see can_view_student_overview.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        params = StudentOverviewQuerySerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        student = get_object_or_404(Student.objects.select_related('user'), user_id=pk)
        if not can_view_student_overview(request.user, student):
            return Response({'detail': NO_ACCESS_STUDENT}, status=status.HTTP_403_FORBIDDEN)
        return Response(build_student_overview(student, params.validated_data.get('quarter')))


class StudentPsychologicalStateListAPIView(ListAPIView):
    """
    GET students/<student_pk>/psychological-states/?name= — the history,
    newest first, paginated (spec 0019). Same access as the detail view.
    """
    permission_classes = [IsAuthenticated]
    pagination_class = StudentListPagination

    def get_queryset(self):
        student = get_object_or_404(Student, pk=self.kwargs['pk'])
        if not can_view_student(self.request.user, student):
            self.permission_denied(self.request, message=NO_ACCESS_STUDENT)
        states = PsychologicalState.objects.filter(
            student=student,
        ).select_related('added_by').order_by('-time_added', '-id')
        name = self.request.query_params.get('name')
        return states.filter(name=name) if name else states

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.get_queryset())
        return self.get_paginated_response([psychological_state_record(s) for s in page])


class StudentProfileUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated,  CanModifyStudent]

    def patch(self, request, pk):
        # get_object_or_404 + an explicit object-permission check: this is a plain
        # APIView, so DRF never calls check_object_permissions() for us and
        # CanModifyStudent (which only defines has_object_permission) would
        # otherwise never run — letting any authenticated user edit any student.
        student = get_object_or_404(
            Student.objects.select_related('user'), pk=pk
        )
        self.check_object_permissions(request, student)

        serializer = StudentProfileUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = student.user
        for field in ('email', 'first_name', 'last_name', 'phone_number', 'date_of_birth', 'address'):
            if field in data:
                setattr(user, field, data[field])
        user.save()

        # Each of the three lookups below used to `except DoesNotExist: pass`,
        # which returned 200 with the change silently discarded — indistinguishable
        # from success to the client. Once scoping is enforced they would swallow a
        # *cross-school* id the same way, so a school-A admin could send school B's
        # class_group and be told it worked. A supplied id that does not resolve is
        # a validation error.
        if 'school_group' in data and data['school_group']:
            from apps.authentication.models import SchoolGroup
            try:
                student.school_group = SchoolGroup.objects.get(id=data['school_group'])
            except SchoolGroup.DoesNotExist:
                raise ValidationError(
                    {'school_group': [f"Invalid pk \"{data['school_group']}\" - object does not exist."]}
                )

        if 'medical_features' in data:
            student.medical_features = data['medical_features']

        if 'class_group' in data and data['class_group']:
            try:
                class_group = ClassGroup.objects.get(id=data['class_group'])
            except ClassGroup.DoesNotExist:
                raise ValidationError(
                    {'class_group': [f"Invalid pk \"{data['class_group']}\" - object does not exist."]}
                )
            try:
                # The class group's own year, not the student's: enrollment is
                # what binds a student to a year, and the group already names
                # one. Falling back to the school's active year covers a group
                # with none — the manager is scoped, so "active" here can only
                # mean this school's.
                academic_year = (
                    class_group.academic_year
                    or AcademicYear.objects.filter(is_active=True).first()
                )
                if academic_year:
                    Enrollment.enroll_student(student, class_group, academic_year)
            except DjangoValidationError as exc:
                return Response(
                    {'detail': '; '.join(exc.messages)},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        student.save()
        return Response(StudentDetailSerializer(student).data)


# ── Psychological States ──

class PsychologicalStateCreateAPIView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAdminOrSupervisor | IsPsychologist]

    def post(self, request, pk):
        try:
            student = Student.objects.get(pk=pk)
        except Student.DoesNotExist:
            return Response(
                {'detail': STUDENT_NOT_FOUND},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not can_access_student(request.user, student):
            return Response(
                {'detail': NO_ACCESS_STUDENT},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = PsychologicalStateCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # PsychologicalStateTemplates is a tenant root with a NOT NULL school and
        # no parent to derive one from, so it has to be supplied here. The state
        # is about the student, so the student's school owns the template; the
        # actor's school is the fallback for the (data-defect) case of a student
        # without one. `name` alone still gates the lookup because the column is
        # globally unique until Phase 6 relaxes it to unique(school, name).
        if not PsychologicalStateTemplates.objects.filter(name=data['state_name']).exists():
            PsychologicalStateTemplates.objects.create(
                name=data['state_name'],
                comment=data.get('comment', ''),
                school_id=student.user.school_id or request.user.school_id,
            )

        state = PsychologicalState.objects.create(
            name=data['state_name'],
            comment=data.get('comment', ''),
            score=data['score'],
            student=student,
            added_by=request.user,
        )
        return Response({
            'id': state.id,
            'name': state.name,
            'score': state.score,
            'comment': state.comment,
            'time_added': state.time_added.isoformat() if state.time_added else None,
        }, status=status.HTTP_201_CREATED)


class PsychologicalStateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAdminOrSupervisor]

    def delete(self, request, pk):
        try:
            obj = PsychologicalState.objects.select_related('student').get(pk=pk)
        except PsychologicalState.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

        if obj.student and not can_access_student(request.user, obj.student):
            return Response(
                {'detail': NO_ACCESS_STUDENT},
                status=status.HTTP_403_FORBIDDEN,
            )

        obj.delete(user=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PsychologicalStateTemplateListAPIView(ListAPIView):
    serializer_class = PsychologicalStateTemplateSerializer
    # CanAccessStudent only defines has_object_permission, which a ListAPIView
    # never invokes — it was a no-op here. These templates populate the
    # psychological-state creation form, so they match that view's audience.
    permission_classes = [IsAuthenticated, IsTeacherAdminOrSupervisor | IsPsychologist]
    pagination_class = None

    def get_queryset(self):
        # Resolved per request, not at import: a class-body queryset
        # would bake the school scope when the module loads.
        return PsychologicalStateTemplates.objects.all()


# ── Student Self-Service ──

class StudentMySubjectsAPIView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def get(self, request):
        student = Student.objects.select_related('user').get(user=request.user)
        enrollment = student.get_current_enrollment()
        if not enrollment:
            return Response([])

        offerings = list(SubjectOffering.objects.filter(
            class_group=enrollment.class_group,
            class_group__academic_year=enrollment.academic_year,
        ).select_related('subject', 'class_group', 'class_group__grade_level'))

        offering_ids = [o.id for o in offerings]

        primary_assignments = TeachingAssignment.objects.filter(
            offering_id__in=offering_ids, role='primary', quarter__isnull=False,
        ).select_related('teacher__user').order_by('offering_id', 'quarter')
        teacher_by_offering = {ta.offering_id: ta.teacher for ta in primary_assignments}

        # The marks teachers entered (spec 0008), not ones derived from topics.
        marks = {
            (row.offering_id, row.quarter): row.grade
            for row in QuarterGrade.objects.filter(student=student, offering_id__in=offering_ids)
        }

        result = []
        for offering in offerings:
            teacher = teacher_by_offering.get(offering.id)
            teacher_data = None
            if teacher:
                avatar_url = teacher.user.avatar.url if teacher.user.avatar else None
                teacher_data = {
                    'id': teacher.user.id,
                    'full_name': teacher.user.get_full_name(),
                    'avatar': avatar_url,
                }

            quarter_grades = {str(q): marks.get((offering.id, q)) for q in (1, 2, 3, 4)}
            graded = [g for g in quarter_grades.values() if g is not None]
            student_grade = round(sum(graded) / len(graded), 1) if graded else 0

            result.append({
                'offering_id': offering.id,
                'subject_id': offering.subject_id,
                'subject_name': offering.subject.name,
                'language': offering.subject.language_group,
                'teacher': teacher_data,
                'class_group_name': str(offering.class_group),
                'student_grade': student_grade,
                'quarter_grades': quarter_grades,
            })

        serializer = StudentMySubjectSerializer(result, many=True)
        return Response(serializer.data)


class StudentMyTeachersAPIView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def get(self, request):
        student = Student.objects.get(user=request.user)
        enrollment = student.get_current_enrollment()
        if not enrollment:
            return Response([])

        assignments = TeachingAssignment.objects.filter(
            offering__class_group=enrollment.class_group,
            offering__class_group__academic_year=enrollment.academic_year,
            quarter__isnull=False,
        ).select_related('teacher__user', 'offering__subject')

        teacher_map = {}
        for a in assignments:
            tid = a.teacher.id
            if tid not in teacher_map:
                avatar_url = a.teacher.user.avatar.url if a.teacher.user.avatar else None
                teacher_map[tid] = {
                    'id': a.teacher.user.id,
                    'full_name': a.teacher.user.get_full_name(),
                    'avatar': avatar_url,
                    'email': a.teacher.user.email,
                    'subjects': [],
                }
            subj_name = a.offering.subject.name
            if subj_name not in teacher_map[tid]['subjects']:
                teacher_map[tid]['subjects'].append(subj_name)

        serializer = StudentMyTeacherSerializer(list(teacher_map.values()), many=True)
        return Response(serializer.data)


class StudentClassmatesAPIView(APIView):
    permission_classes = [IsAuthenticated, IsStudent]

    def get(self, request):
        student = Student.objects.get(user=request.user)
        enrollment = student.get_current_enrollment()
        if not enrollment:
            return Response([])

        classmates = Student.objects.filter(
            enrollments__class_group=enrollment.class_group,
            enrollments__class_group__academic_year=enrollment.academic_year,
            enrollments__status='active',
            enrollments__is_deleted=False,
        ).exclude(id=student.id).select_related('user').distinct()

        search = request.query_params.get('search')
        if search:
            from django.db.models import Q
            classmates = classmates.filter(
                Q(user__first_name__icontains=search) |
                Q(user__last_name__icontains=search)
            )

        offerings = list(SubjectOffering.objects.filter(
            class_group=enrollment.class_group,
            class_group__academic_year=enrollment.academic_year,
        ))
        classmate_list = list(classmates)

        # The marks teachers entered (spec 0008), not ones derived from topics.
        # Averaged the way StudentDetailSerializer does, so a classmate's total
        # here matches the one on their profile.
        marks_by_quarter = defaultdict(lambda: defaultdict(list))
        for row in QuarterGrade.objects.filter(
            student__in=classmate_list, offering__in=offerings,
        ):
            marks_by_quarter[row.student_id][row.quarter].append(row.grade)

        result = []
        for cm in classmate_list:
            quarter_averages = [
                round(sum(grades) / len(grades), 1)
                for grades in marks_by_quarter[cm.id].values()
            ]
            avg = (
                round(sum(quarter_averages) / len(quarter_averages), 2)
                if quarter_averages else 0
            )

            avatar_url = cm.user.avatar.url if cm.user.avatar else None
            result.append({
                'id': cm.id,
                'full_name': cm.user.get_full_name(),
                'avatar': avatar_url,
                'email': cm.user.email,
                'student_total_grade': avg,
            })

        serializer = StudentClassmateSerializer(result, many=True)
        return Response(serializer.data)
