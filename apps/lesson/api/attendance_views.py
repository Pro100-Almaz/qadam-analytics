"""
CRUD endpoints for subject schedules, their weekly sessions and attendance.

Teachers read schedules cumulatively through their latest assigned quarter;
homeroom reach remains additive for the class and its подгруппы.

Write access is narrower, and follows the same rules everywhere in this module:
- Admin / Supervisor / Principal — any subject, any class group
- Teacher                       — only offerings they are assigned to
- HomeroomTeacher               — any subject taught to their homeroom class,
                                  in the class itself or in one of its подгруппы
Students and parents get read-only access to their own (or their children's)
schedules and attendance — except for the per-session attendance list, which
students cannot read at all.

A schedule may also carry no offering at all — a free entry named by its own
`description` (a break, an assembly, a club slot). Those belong to no class
group, so everyone can read them and only admin roles may write them.

Sessions are slots in time: `weekday` plus `time_start`/`time_end`, ordered by
clock time. Two sessions of one schedule may not overlap on the same weekday.
"""

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.authentication.models import Parent, Student, Teacher
from apps.home.models import ClassGroupCollection, Enrollment, SubjectOffering, TeachingAssignment
from apps.lesson.api.analytics_common import bool_param
from apps.lesson.models import ScheduleAttendance, ScheduleSession, SubjectSchedule
from core.error_messages import (
    ATTENDANCE_ALREADY_RECORDED, NO_PERMISSION, OWN_OFFERINGS_ONLY,
)
from apps.lesson.services import build_other_sessions_map, record_attendance, save_attendance_marks
from core.permissions import (
    IsNotStudent,
    IsTeacherAdminOrSupervisor,
    can_manage_offering_schedule,
    is_admin_role,
    is_teacher_role,
    teacher_homeroom_class_group_ids_with_subgroups,
)

from apps.lesson.api.serializers import (
    OfferingAttendanceBatchSerializer,
    OfferingAttendanceMarkSerializer,
    ScheduleAttendanceSerializer,
    ScheduleAttendanceWriteSerializer,
    ScheduleSessionSerializer,
    ScheduleSessionWriteSerializer,
    SubjectScheduleSerializer,
    SubjectScheduleWriteSerializer,
    TeachingAssignmentListSerializer,
)


class SchedulePagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200


# ── Queryset scoping ──


class CustomQueryset:
    @classmethod
    def schedule_queryset(cls, user, only_mine=False):
        """SubjectSchedules visible to the requesting user.

        Admin roles see every schedule. Teachers see assigned offering quarters
        cumulatively plus homeroom classes and подгруппы. Students and parents
        remain limited to their own class groups.

        Writing is unaffected — that still goes through can_manage_schedule().
        """
        qs = SubjectSchedule.objects.select_related(
            'offering', 'offering__subject',
            'offering__class_group', 'offering__class_group__academic_year',
            'class_group', 'class_group__grade_level', 'class_group__academic_year',
        ).prefetch_related('sessions')

        if not only_mine and is_admin_role(user):
            return qs

        return cls._filter_qs_by_roles(qs, user, include_offering_less=True)

    @classmethod
    def teaching_assignment_queryset(cls, user):
        """TeachingAssignments visible to the requesting user — same rules as schedules."""
        qs = TeachingAssignment.objects.select_related(
            'teacher', 'teacher__user',
            'offering', 'offering__subject',
            'offering__class_group', 'offering__class_group__grade_level',
            'offering__class_group__academic_year',
        )

        return cls._filter_qs_by_roles(qs, user)

    @staticmethod
    def _filter_qs_by_roles(qs, user, include_offering_less=False):
        """
        Narrow a queryset of offering-bound rows to what `user` may see.

        `include_offering_less` widens the result with the rows that carry no
        offering at all — free schedule entries such as breaks or assemblies.
        They belong to no class group, so no role filter can reach them; they
        are school-wide by nature and readable by anyone. Only schedules have
        them, which is why teaching assignments leave the flag off.
        """
        extra = Q(offering__isnull=True) if include_offering_less else Q(pk__in=[])

        if is_admin_role(user):
            return qs

        if is_teacher_role(user):
            teacher = Teacher.objects.filter(user=user).first()
            if teacher is None:
                return qs.filter(extra)
            return qs.filter(teacher_offering_filter(teacher) | extra)

        if user.is_student():
            student = Student.objects.filter(user=user).first()
            if student is None:
                return qs.filter(extra)
            return qs.filter(
                Q(offering__class_group_id__in=active_class_group_ids([student]))
                | extra
            )

        if user.is_parent():
            parent = Parent.objects.filter(user=user).first()
            if parent is None:
                return qs.filter(extra)
            return qs.filter(
                Q(
                    offering__class_group_id__in=active_class_group_ids(
                        parent.students.all()
                    )
                )
                | extra
            )

        return qs.filter(extra)


def can_manage_schedule(user, schedule):
    """
    Write rights on a schedule row and everything hanging off it.

    A schedule with an offering follows the usual offering rules; one without
    is school-wide and only admin roles may touch it, since there is no class
    group or teaching assignment to derive ownership from.
    """
    if schedule.offering_id is None:
        return is_admin_role(user)
    return can_manage_offering_schedule(
        user, schedule.offering, schedule.quarter, writes=True,
    )


def active_class_group_ids(students):
    return Enrollment.objects.filter(
        student__in=students, status='active',
    ).values_list('class_group_id', flat=True)


def teacher_offering_filter(teacher):
    """Offerings a teacher may see: their own subjects + their homeroom class.

    The homeroom side reaches the class's подгруппы too — a subgroup takes its
    homeroom teacher from the class whose constellation holds it.
    """
    assignments = TeachingAssignment.objects.filter(
        teacher=teacher,
        offering_id=OuterRef('offering_id'),
        quarter__isnull=False,
        quarter__gte=OuterRef('quarter'),
    )
    homeroom_ids = teacher_homeroom_class_group_ids_with_subgroups(teacher)
    return Q(Exists(assignments)) | Q(offering__class_group_id__in=homeroom_ids)


def session_queryset(user):
    """ScheduleSessions belonging to schedules the user can see."""
    return ScheduleSession.objects.filter(
        schedule__in=CustomQueryset.schedule_queryset(user).values('id')
    ).select_related(
        'schedule', 'schedule__offering', 'schedule__offering__subject',
        'schedule__offering__class_group',
    )


def attendance_queryset(user):
    """
    Attendance rows visible to the requesting user.

    Staff see every student in the schedules they can access; students see only
    their own rows and parents only their children's.
    """
    qs = ScheduleAttendance.objects.select_related(
        'student', 'student__user', 'session', 'session__schedule',
        'session__schedule__offering', 'session__schedule__offering__subject',
        'session__schedule__offering__class_group',
    )

    if is_admin_role(user) or is_teacher_role(user):
        return qs.filter(session__in=session_queryset(user).values('id'))

    if user.is_student():
        student = Student.objects.filter(user=user).first()
        if student is None:
            return qs.none()
        return qs.filter(student=student)

    if user.is_parent():
        parent = Parent.objects.filter(user=user).first()
        if parent is None:
            return qs.none()
        return qs.filter(student__in=parent.students.all())

    return qs.none()


def session_attendance_queryset(user):
    """
    Attendance rows for the per-session list, unscoped by offering.

    Unlike attendance_queryset() this does not restrict staff and teachers to
    the offerings they own — any session is readable, whoever teaches it.
    Parents stay limited to their own children; students never reach this
    (IsNotStudent gates the endpoint).
    """
    qs = ScheduleAttendance.objects.select_related(
        'student', 'student__user', 'session', 'session__schedule',
        'session__schedule__offering', 'session__schedule__offering__subject',
        'session__schedule__offering__class_group',
    )

    if user.is_parent():
        parent = Parent.objects.filter(user=user).first()
        if parent is None:
            return qs.none()
        return qs.filter(student__in=parent.students.all())

    return qs


def class_group_schedule_filter(class_group_ids):
    """Schedules belonging to any of these class groups.

    A schedule names its class group directly, but rows created before that
    field existed only carry it through their offering — match either.
    """
    return (
        Q(class_group_id__in=class_group_ids)
        | Q(offering__class_group_id__in=class_group_ids)
    )


def class_group_ids_param(params):
    """The class group asked for, optionally widened to its подгруппы.

    Returns (ids, error). `include_minor_groups` alone does nothing: there is
    no class group to take the subgroups of.
    """
    raw = params.get('class_group')
    if not raw:
        return None, None

    try:
        class_group_id = int(raw)
    except (TypeError, ValueError):
        return None, Response(
            {'detail': 'Invalid class_group. Use a class group id.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    ids = [class_group_id]
    if bool_param(params, 'include_minor_groups', False):
        ids += list(
            ClassGroupCollection.minor_groups_of(class_group_id)
            .values_list('id', flat=True)
        )
    return ids, None


def apply_schedule_filters(schedules, params, *, require_teacher=False, require_quarter=False):
    teacher_id = params.get('teacher')
    quarter = params.get('quarter')

    if require_teacher and not teacher_id:
        return None, Response(
            {'detail': 'teacher is required. Use a teacher profile id.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if require_quarter and not quarter:
        return None, Response(
            {'detail': 'quarter is required. Use 1, 2, 3, or 4.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if teacher_id and teacher_id != 'all':
        try:
            teacher_id = int(teacher_id)
        except (TypeError, ValueError):
            return None, Response(
                {'detail': 'Invalid teacher. Use a teacher profile id.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        schedules = schedules.filter(
            offering__teaching_assignments__teacher_id=teacher_id,
            offering__teaching_assignments__is_deleted=False,
        )

    if quarter and quarter != 'all':
        try:
            quarter = int(quarter)
        except (TypeError, ValueError):
            return None, Response(
                {'detail': 'Invalid quarter. Use 1, 2, 3, or 4.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if quarter not in (1, 2, 3, 4):
            return None, Response(
                {'detail': 'Invalid quarter. Use 1, 2, 3, or 4.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        schedules = schedules.filter(quarter=quarter)

    return schedules, None


# ── Teaching assignments ──

class TeachingAssignmentListAPIView(APIView):
    """
    GET teaching-assignments/ — offerings of active subjects with their teacher.

    One row per visible offering quarter, carrying its primary teacher.
    """
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses=TeachingAssignmentListSerializer(many=True),
        parameters=[
            OpenApiParameter('academic_year', int),
            OpenApiParameter('class_group', int),
            OpenApiParameter('quarter', int),
            OpenApiParameter('page', int),
            OpenApiParameter('page_size', int),
        ],
    )
    def get(self, request):
        rows =CustomQueryset.teaching_assignment_queryset(request.user).filter(
            role='primary',
            quarter__isnull=False,
            offering__subject__status='active',
        )

        params = request.query_params
        if params.get('academic_year'):
            rows = rows.filter(offering__class_group__academic_year_id=params['academic_year'])
        if params.get('class_group'):
            rows = rows.filter(offering__class_group_id=params['class_group'])
        if params.get('quarter'):
            try:
                quarter = int(params['quarter'])
            except (TypeError, ValueError):
                quarter = None
            if quarter not in (1, 2, 3, 4):
                return Response(
                    {'detail': 'Invalid quarter. Use 1, 2, 3, or 4.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            rows = rows.filter(quarter=quarter)

        rows = rows.order_by(
            'offering__subject__name', 'offering__class_group_id', 'quarter',
        )

        paginator = SchedulePagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        serializer = TeachingAssignmentListSerializer(
            page, many=True, context={'request': request},
        )
        return paginator.get_paginated_response(serializer.data)


# ── Subject schedules ──

class SubjectScheduleListCreateAPIView(APIView):
    """
    GET  subject-schedules/   — list schedules visible to the user
    POST subject-schedules/   — create a schedule for an offering, or a free
                                entry carrying only a description
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), IsTeacherAdminOrSupervisor()]
        return [IsAuthenticated()]

    @extend_schema(
        responses=SubjectScheduleSerializer(many=True),
        parameters=[
            OpenApiParameter('offering', int),
            OpenApiParameter('quarter', int),
            OpenApiParameter('teacher', int),
            OpenApiParameter('class_group', int),
            OpenApiParameter(
                'include_minor_groups', bool,
                description=(
                    'With `class_group`, also return the schedules of the '
                    'подгруппы bound to that class group. Ignored on its own.'
                ),
            ),
            OpenApiParameter(
                'only_mine', bool,
                description=(
                    'Narrow the list to the caller\'s own timetable — the '
                    'offerings they teach plus their homeroom class groups and '
                    'подгруппы. Off by default: staff read every schedule.'
                ),
            ),
            OpenApiParameter('subject', int),
            OpenApiParameter('academic_year', int),
            OpenApiParameter(
                'type', str,
                description=(
                    '"subject" for schedules bound to an offering, "other" for '
                    'free entries carrying only a description.'
                ),
                enum=[SubjectSchedule.SUBJECT_CHOICE, SubjectSchedule.OTHER_CHOICE],
            ),
            OpenApiParameter('page', int),
            OpenApiParameter('page_size', int),
        ],
    )
    def get(self, request):
        params = request.query_params
        schedules = CustomQueryset.schedule_queryset(
            request.user, only_mine=bool_param(params, 'only_mine', False),
        )

        if params.get('offering'):
            schedules = schedules.filter(offering_id=params['offering'])
        schedules, error = apply_schedule_filters(schedules, params)
        if error:
            return error
        class_group_ids, error = class_group_ids_param(params)
        if error:
            return error
        if class_group_ids:
            schedules = schedules.filter(class_group_schedule_filter(class_group_ids))
        if params.get('subject'):
            schedules = schedules.filter(offering__subject_id=params['subject'])
        if params.get('academic_year'):
            schedules = schedules.filter(
                offering__class_group__academic_year_id=params['academic_year']
            )
        if params.get('type') == SubjectSchedule.SUBJECT_CHOICE:
            schedules = schedules.filter(offering__isnull=False)
        elif params.get('type') == SubjectSchedule.OTHER_CHOICE:
            schedules = schedules.filter(offering__isnull=True)

        schedules = schedules.order_by(
            'offering__class_group_id', 'offering__subject__name',
            'description', 'quarter',
        )

        paginator = SchedulePagination()
        page = paginator.paginate_queryset(schedules, request, view=self)
        serializer = SubjectScheduleSerializer(
            page,
            many=True,
            context={
                'request': request,
                'other_sessions_map': build_other_sessions_map(page),
            },
        )
        return paginator.get_paginated_response(serializer.data)

    @extend_schema(
        request=SubjectScheduleWriteSerializer,
        responses={201: SubjectScheduleSerializer},
    )
    def post(self, request):
        serializer = SubjectScheduleWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        offering = serializer.validated_data.get('offering')
        if offering is None:
            # A free entry belongs to no offering, so only admin roles may add one.
            if not is_admin_role(request.user):
                return Response(
                    {'detail': NO_PERMISSION}, status=status.HTTP_403_FORBIDDEN,
                )
        elif not can_manage_offering_schedule(
            request.user, offering, serializer.validated_data['quarter'],
        ):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        schedule = serializer.save()
        return Response(
            SubjectScheduleSerializer(schedule, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class CalendarSubjectScheduleListAPIView(APIView):
    """
    GET calendar/subjects/ — subject schedules for one teacher and quarter.

    The frontend groups the returned `sessions` by weekday.
    """
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses=SubjectScheduleSerializer(many=True),
        parameters=[
            OpenApiParameter('teacher', int, required=True),
            OpenApiParameter('quarter', int, required=True),
        ],
    )
    def get(self, request):
        schedules = CustomQueryset.schedule_queryset(request.user).filter(
            offering__isnull=False,
        )
        schedules, error = apply_schedule_filters(
            schedules,
            request.query_params,
            require_teacher=True,
            require_quarter=True,
        )
        if error:
            return error

        schedules = schedules.distinct().order_by(
            'offering__subject__name',
            'offering__class_group_id',
            'id',
        )
        schedule_list = list(schedules)
        serializer = SubjectScheduleSerializer(
            schedule_list,
            many=True,
            context={
                'request': request,
                'other_sessions_map': build_other_sessions_map(schedule_list),
            },
        )
        return Response(serializer.data)


class SubjectScheduleDetailAPIView(APIView):
    """
    GET    subject-schedules/<pk>/  — schedule with its sessions
    PATCH  subject-schedules/<pk>/  — update offering / description / quarter
    DELETE subject-schedules/<pk>/  — delete schedule (cascades to sessions)
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsTeacherAdminOrSupervisor()]

    @extend_schema(responses=SubjectScheduleSerializer)
    def get(self, request, pk):
        schedule = get_object_or_404(CustomQueryset.schedule_queryset(request.user), pk=pk)
        return Response(
            SubjectScheduleSerializer(schedule, context={'request': request}).data
        )

    @extend_schema(
        request=SubjectScheduleWriteSerializer,
        responses=SubjectScheduleSerializer,
    )
    def patch(self, request, pk):
        schedule = get_object_or_404(
            SubjectSchedule.objects.select_related('offering'), pk=pk
        )
        if not can_manage_schedule(request.user, schedule):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        serializer = SubjectScheduleWriteSerializer(
            schedule, data=request.data, partial=True,
        )
        serializer.is_valid(raise_exception=True)

        # Moving a schedule to another offering requires rights on the target too.
        target_offering = serializer.validated_data.get('offering', schedule.offering)
        target_quarter = serializer.validated_data.get('quarter', schedule.quarter)
        if target_offering and not can_manage_offering_schedule(
            request.user, target_offering, target_quarter,
        ):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        schedule = serializer.save()
        schedule = get_object_or_404(CustomQueryset.schedule_queryset(request.user), pk=schedule.pk)
        return Response(
            SubjectScheduleSerializer(schedule, context={'request': request}).data
        )

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        schedule = get_object_or_404(
            SubjectSchedule.objects.select_related('offering'), pk=pk
        )
        if not can_manage_schedule(request.user, schedule):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        schedule.delete(user=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ── Schedule sessions ──

class ScheduleSessionListCreateAPIView(APIView):
    """
    GET  subject-schedules/<schedule_id>/sessions/   — weekly slots of a schedule
    POST subject-schedules/<schedule_id>/sessions/   — add a slot
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), IsTeacherAdminOrSupervisor()]
        return [IsAuthenticated()]

    @extend_schema(responses=ScheduleSessionSerializer(many=True))
    def get(self, request, schedule_id):
        schedule = get_object_or_404(CustomQueryset.schedule_queryset(request.user), pk=schedule_id)
        sessions = schedule.sessions.order_by('weekday', 'time_start', 'time_end')
        return Response(ScheduleSessionSerializer(sessions, many=True).data)

    @extend_schema(
        request=ScheduleSessionWriteSerializer,
        responses={201: ScheduleSessionSerializer},
    )
    def post(self, request, schedule_id):
        schedule = get_object_or_404(
            SubjectSchedule.objects.select_related('offering'), pk=schedule_id
        )
        if not can_manage_schedule(request.user, schedule):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        serializer = ScheduleSessionWriteSerializer(
            data=request.data, context={'request': request, 'schedule': schedule},
        )
        serializer.is_valid(raise_exception=True)
        session = serializer.save(schedule=schedule)

        return Response(
            ScheduleSessionSerializer(session).data,
            status=status.HTTP_201_CREATED,
        )


class ScheduleSessionDetailAPIView(APIView):
    """
    GET    schedule-sessions/<pk>/  — single slot
    PATCH  schedule-sessions/<pk>/  — change weekday / time_start / time_end
    DELETE schedule-sessions/<pk>/  — delete slot (cascades to its attendance)
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsTeacherAdminOrSupervisor()]

    @extend_schema(responses=ScheduleSessionSerializer)
    def get(self, request, pk):
        session = get_object_or_404(session_queryset(request.user), pk=pk)
        return Response(ScheduleSessionSerializer(session).data)

    @extend_schema(
        request=ScheduleSessionWriteSerializer,
        responses=ScheduleSessionSerializer,
    )
    def patch(self, request, pk):
        session = get_object_or_404(
            ScheduleSession.objects.select_related('schedule', 'schedule__offering'),
            pk=pk,
        )
        if not can_manage_schedule(request.user, session.schedule):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        serializer = ScheduleSessionWriteSerializer(
            session,
            data=request.data,
            partial=True,
            context={'request': request, 'schedule': session.schedule},
        )
        serializer.is_valid(raise_exception=True)
        session = serializer.save()

        return Response(ScheduleSessionSerializer(session).data)

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        session = get_object_or_404(
            ScheduleSession.objects.select_related('schedule', 'schedule__offering'),
            pk=pk,
        )
        if not can_manage_schedule(request.user, session.schedule):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        session.delete(user=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ── Attendance ──

class OfferingAttendanceBulkAPIView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAdminOrSupervisor]

    @extend_schema(
        request=OfferingAttendanceBatchSerializer,
        responses=OfferingAttendanceMarkSerializer(many=True),
    )
    def post(self, request, offering_id):
        offering = get_object_or_404(SubjectOffering, pk=offering_id)
        serializer = OfferingAttendanceBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        marks = serializer.validated_data['marks']
        session_ids = {mark['session'] for mark in marks}
        sessions = ScheduleSession.objects.select_related('schedule__offering').filter(
            schedule__offering=offering, schedule__is_deleted=False,
        ).in_bulk(session_ids)
        if sessions.keys() != session_ids:
            return Response({'marks': ['Unknown session for this offering.']}, status=status.HTTP_400_BAD_REQUEST)
        schedules = {session.schedule_id: session.schedule for session in sessions.values()}
        if any(not can_manage_schedule(request.user, schedule) for schedule in schedules.values()):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        student_ids = {mark['student'] for mark in marks}
        students = Student.objects.select_related('user').filter(
            enrollments__class_group_id=offering.class_group_id,
            enrollments__class_group__academic_year_id=offering.academic_year_id,
            enrollments__status='active', enrollments__is_deleted=False,
        ).in_bulk(student_ids)
        if students.keys() != student_ids:
            return Response(
                {'marks': ['A student is not enrolled in this class group.']},
                status=status.HTTP_400_BAD_REQUEST,
            )

        result = save_attendance_marks(sessions, students, serializer.validated_data['date'], marks, request.user)
        return Response(result)


class ScheduleAttendanceListCreateAPIView(APIView):
    """
    GET  schedule-sessions/<session_id>/attendance/  — attendance rows for a slot
    POST schedule-sessions/<session_id>/attendance/  — record one student's attendance;
                                                      201 when new, 200 when it
                                                      updated the slot's row

    Students are shut out of the list entirely; they read their own attendance
    through students/<student_id>/attendance/ instead.

    GET reads any session regardless of who teaches the offering; POST still
    requires rights on that offering.
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), IsTeacherAdminOrSupervisor()]
        return [IsAuthenticated(), IsNotStudent()]

    @extend_schema(
        responses=ScheduleAttendanceSerializer(many=True),
        parameters=[
            OpenApiParameter('date', OpenApiTypes.DATE),
            OpenApiParameter('date_from', OpenApiTypes.DATE),
            OpenApiParameter('date_to', OpenApiTypes.DATE),
            OpenApiParameter('student', int),
            OpenApiParameter('status', str),
            OpenApiParameter('page', int),
            OpenApiParameter('page_size', int),
        ],
    )
    def get(self, request, session_id):
        # Readable for any session, not just the caller's own offerings, so a
        # 404 here means the session genuinely does not exist.
        get_object_or_404(ScheduleSession, pk=session_id)

        rows = session_attendance_queryset(request.user).filter(session_id=session_id)

        params = request.query_params
        if params.get('date'):
            rows = rows.filter(date=params['date'])
        if params.get('date_from'):
            rows = rows.filter(date__gte=params['date_from'])
        if params.get('date_to'):
            rows = rows.filter(date__lte=params['date_to'])
        if params.get('student'):
            rows = rows.filter(student_id=params['student'])
        if params.get('status'):
            rows = rows.filter(status=params['status'])

        rows = rows.order_by('-date', 'student__user__last_name', 'student_id')

        paginator = SchedulePagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        serializer = ScheduleAttendanceSerializer(
            page, many=True, context={'request': request},
        )
        return paginator.get_paginated_response(serializer.data)

    @extend_schema(
        request=ScheduleAttendanceWriteSerializer,
        responses={201: ScheduleAttendanceSerializer},
    )
    def post(self, request, session_id):
        session = get_object_or_404(
            ScheduleSession.objects.select_related('schedule', 'schedule__offering'),
            pk=session_id,
        )
        if not can_manage_schedule(request.user, session.schedule):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)

        serializer = ScheduleAttendanceWriteSerializer(
            data=request.data, context={'request': request, 'session': session},
        )
        serializer.is_valid(raise_exception=True)
        # Upsert: a slot that already has a row is updated, not refused, so a
        # re-saved register keeps the teacher's latest mark (spec 0004).
        attendance, created = record_attendance(
            session=session,
            student=serializer.validated_data['student'],
            date=serializer.validated_data['date'],
            attendance_status=serializer.validated_data['status'],
            user=request.user,
        )

        return Response(
            ScheduleAttendanceSerializer(
                attendance, context={'request': request},
            ).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class ScheduleAttendanceDetailAPIView(APIView):
    """
    GET    attendance/<pk>/  — single attendance row
    PATCH  attendance/<pk>/  — change status / date / student
    DELETE attendance/<pk>/  — remove the row
    """

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsTeacherAdminOrSupervisor()]

    @extend_schema(responses=ScheduleAttendanceSerializer)
    def get(self, request, pk):
        attendance = get_object_or_404(attendance_queryset(request.user), pk=pk)
        return Response(
            ScheduleAttendanceSerializer(
                attendance, context={'request': request},
            ).data
        )

    @extend_schema(
        request=ScheduleAttendanceWriteSerializer,
        responses=ScheduleAttendanceSerializer,
    )
    def patch(self, request, pk):
        attendance = self._get_writable(request, pk)
        if isinstance(attendance, Response):
            return attendance

        serializer = ScheduleAttendanceWriteSerializer(
            attendance,
            data=request.data,
            partial=True,
            context={'request': request, 'session': attendance.session},
        )
        serializer.is_valid(raise_exception=True)
        try:
            # The serializer refuses a move onto an occupied slot; the
            # constraint catches the slot filling between that check and here.
            with transaction.atomic():
                attendance = serializer.save(marked_by=request.user)
        except IntegrityError:
            return Response(
                {'non_field_errors': [ATTENDANCE_ALREADY_RECORDED]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            ScheduleAttendanceSerializer(
                attendance, context={'request': request},
            ).data
        )

    @extend_schema(responses={204: None})
    def delete(self, request, pk):
        attendance = self._get_writable(request, pk)
        if isinstance(attendance, Response):
            return attendance

        attendance.delete(user=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @staticmethod
    def _get_writable(request, pk):
        attendance = get_object_or_404(
            ScheduleAttendance.objects.select_related(
                'session', 'session__schedule', 'session__schedule__offering',
            ),
            pk=pk,
        )
        if not can_manage_schedule(request.user, attendance.session.schedule):
            return Response({'detail': OWN_OFFERINGS_ONLY}, status=status.HTTP_403_FORBIDDEN)
        return attendance


class StudentAttendanceListAPIView(APIView):
    """GET students/<student_id>/attendance/ — one student's attendance history."""
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses=ScheduleAttendanceSerializer(many=True),
        parameters=[
            OpenApiParameter('date_from', OpenApiTypes.DATE),
            OpenApiParameter('date_to', OpenApiTypes.DATE),
            OpenApiParameter('offering', int),
            OpenApiParameter('quarter', int),
            OpenApiParameter('status', str),
            OpenApiParameter('page', int),
            OpenApiParameter('page_size', int),
        ],
    )
    def get(self, request, student_id):
        from core.permissions import can_access_student

        student = get_object_or_404(
            Student.objects.select_related('user'), pk=student_id
        )
        if not can_access_student(request.user, student):
            return Response({'detail': NO_PERMISSION}, status=status.HTTP_403_FORBIDDEN)


        rows = attendance_queryset(request.user).filter(student=student)

        params = request.query_params
        if params.get('date_from'):
            rows = rows.filter(date__gte=params['date_from'])
        if params.get('date_to'):
            rows = rows.filter(date__lte=params['date_to'])
        if params.get('offering'):
            rows = rows.filter(session__schedule__offering_id=params['offering'])
        if params.get('quarter'):
            rows = rows.filter(session__schedule__quarter=params['quarter'])
        if params.get('status'):
            rows = rows.filter(status=params['status'])

        # `id` last: lessons at the same date and time would otherwise come
        # back in arbitrary order between requests (spec 0004).
        rows = rows.order_by(
            '-date', 'session__time_start', 'session__time_end', 'id',
        )

        paginator = SchedulePagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        serializer = ScheduleAttendanceSerializer(
            page, many=True, context={'request': request},
        )
        return paginator.get_paginated_response(serializer.data)
