from django.db.models import Avg, Max
from rest_framework import serializers

from apps.authentication.api.serializers import UserSerializer
from apps.authentication.models import (
    Student, Teacher, PsychologicalState, PsychologicalStateTemplates,
)
from apps.home.models import (
    AcademicYear, GradeLevel, ClassGroup,
    Subject, SubjectOffering, TeachingAssignment, Enrollment,
    SubjectAssignment, SubjectGrade, QuarterGrade, AssignmentCategory,
)
from apps.home.services import current_offerings
from apps.home.teaching_assignments import request_can_write
from apps.lesson.models import Lesson, TopicGrade, Topic
from core.serializer_fields import ScopedPrimaryKeyRelatedField


class AcademicYearSerializer(serializers.ModelSerializer):
    current_quarter = serializers.IntegerField(read_only=True)
    quarters = serializers.ListField(read_only=True)

    class Meta:
        model = AcademicYear
        fields = [
            'id', 'year', 'is_active', 'archived',
            'q1_start', 'q1_end', 'q2_start', 'q2_end',
            'q3_start', 'q3_end', 'q4_start', 'q4_end',
            'current_quarter', 'quarters',
        ]


class GradeLevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = GradeLevel
        fields = ['id', 'number']


class ClassGroupSerializer(serializers.ModelSerializer):
    grade_level = GradeLevelSerializer(read_only=True)
    academic_year = AcademicYearSerializer(read_only=True)
    display_name = serializers.CharField(source='__str__', read_only=True)

    class Meta:
        model = ClassGroup
        fields = ['id', 'letter', 'category', 'grade_level', 'academic_year', 'display_name']


class ClassGroupStudentSerializer(serializers.ModelSerializer):
    """One student on a class group's roster, read off their enrollment."""
    id = serializers.IntegerField(source='student.id', read_only=True)
    user = UserSerializer(source='student.user', read_only=True)
    school_group = serializers.PrimaryKeyRelatedField(
        source='student.school_group', read_only=True,
    )
    enrollment_id = serializers.IntegerField(source='id', read_only=True)

    class Meta:
        model = Enrollment
        fields = [
            'id', 'user', 'school_group',
            'enrollment_id', 'status', 'start_date', 'end_date',
        ]


class SubjectSerializer(serializers.ModelSerializer):
    added_by = UserSerializer(read_only=True)

    class Meta:
        model = Subject
        fields = ['id', 'name', 'language_group', 'status', 'added_by']


class SubjectOfferingSerializer(serializers.ModelSerializer):
    subject = SubjectSerializer(read_only=True)
    class_group = ClassGroupSerializer(read_only=True)
    academic_year = AcademicYearSerializer(read_only=True)

    class Meta:
        model = SubjectOffering
        fields = [
            'id', 'subject', 'class_group', 'academic_year',
            'grading_strategy', 'max_points',
        ]


class TeachingAssignmentSerializer(serializers.ModelSerializer):
    offering = SubjectOfferingSerializer(read_only=True)

    class Meta:
        model = TeachingAssignment
        fields = [
            'id', 'offering', 'teacher', 'role',
            'quarter',
        ]


class EnrollmentSerializer(serializers.ModelSerializer):
    class_group = ClassGroupSerializer(read_only=True)
    academic_year = AcademicYearSerializer(read_only=True)

    class Meta:
        model = Enrollment
        fields = [
            'id', 'student', 'class_group', 'academic_year',
            'status', 'start_date', 'end_date',
        ]


# ── Student serializers ──

class StudentListSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    current_class_group = serializers.SerializerMethodField()

    class Meta:
        model = Student
        fields = [
            'id', 'user', 'school_group', 'intake_year',
            'medical_features', 'current_class_group',
        ]

    def get_current_class_group(self, obj):
        class_group = getattr(obj, 'classroom', None)
        if class_group:
            return ClassGroupSerializer(class_group).data
        enrollment = obj.get_current_enrollment()
        if enrollment:
            return ClassGroupSerializer(enrollment.class_group).data
        return None


class AdminStudentListSerializer(StudentListSerializer):
    last_seen_at = serializers.DateTimeField(source='user.last_seen_at', read_only=True)

    class Meta(StudentListSerializer.Meta):
        fields = [*StudentListSerializer.Meta.fields, 'last_seen_at']


class StudentDetailSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    current_class_group = serializers.SerializerMethodField()
    offerings = serializers.SerializerMethodField()
    subject_quarter_grades = serializers.SerializerMethodField()
    total_quarter_grades = serializers.SerializerMethodField()
    cumulative_subject_grades = serializers.SerializerMethodField()
    student_total_grade = serializers.SerializerMethodField()
    psychological_states = serializers.SerializerMethodField()
    parents = serializers.SerializerMethodField()

    class Meta:
        model = Student
        fields = [
            'id', 'user', 'school_group', 'intake_year',
            'medical_features', 'current_class_group', 'offerings',
            'subject_quarter_grades', 'total_quarter_grades',
            'cumulative_subject_grades', 'student_total_grade',
            'psychological_states', 'parents',
        ]

    def _get_grade_context(self, student):
        if hasattr(self, '_grade_cache'):
            return self._grade_cache

        # Major and minor (подгруппа) class groups alike.
        offerings = current_offerings(student)

        # The marks teachers entered (spec 0008), not ones derived from topics.
        marks = {
            (row.offering_id, row.quarter): row.grade
            for row in QuarterGrade.objects.filter(student=student, offering__in=offerings)
        }

        # Mean over the students who have a mark; None when nobody does.
        class_means = {
            (row['offering_id'], row['quarter']): row['mean']
            for row in QuarterGrade.objects.filter(offering__in=offerings)
            .values('offering_id', 'quarter').annotate(mean=Avg('grade'))
        }

        def average(values, digits):
            return round(sum(values) / len(values), digits) if values else 0

        subject_quarter_grades = {}
        subject_class_means = {}
        for quarter in [1, 2, 3, 4]:
            subject_quarter_grades[quarter] = {
                offering.subject.name: marks[offering.id, quarter]
                for offering in offerings if (offering.id, quarter) in marks
            }
            subject_class_means[quarter] = {
                offering.subject.name: class_means.get((offering.id, quarter))
                for offering in offerings
            }

        total_quarter_grades = {
            quarter: average(list(subject_quarter_grades[quarter].values()), 1)
            for quarter in [1, 2, 3, 4]
        }
        student_total_grade = average([g for g in total_quarter_grades.values() if g], 2)

        cumulative_subject_grades = {
            offering.subject.name: average([
                marks[offering.id, q] for q in [1, 2, 3, 4] if (offering.id, q) in marks
            ], 1)
            for offering in offerings
        }

        self._grade_cache = {
            'offerings': offerings,
            'subject_quarter_grades': subject_quarter_grades,
            'subject_class_means': subject_class_means,
            'total_quarter_grades': total_quarter_grades,
            'cumulative_subject_grades': cumulative_subject_grades,
            'student_total_grade': student_total_grade,
        }
        return self._grade_cache

    def get_current_class_group(self, obj):
        enrollment = obj.get_current_enrollment()
        if enrollment:
            return ClassGroupSerializer(enrollment.class_group).data
        return None

    def get_offerings(self, obj):
        ctx = self._get_grade_context(obj)
        return SubjectOfferingSerializer(ctx['offerings'], many=True).data

    def get_subject_quarter_grades(self, obj):
        ctx = self._get_grade_context(obj)
        result = {}
        for quarter, means in ctx['subject_class_means'].items():
            grades = ctx['subject_quarter_grades'][quarter]
            result[str(quarter)] = {
                name: {
                    'grade': round(grades[name], 1) if name in grades else None,
                    'class_mean': round(mean, 1) if mean is not None else None,
                }
                for name, mean in means.items()
            }
        return result

    def get_total_quarter_grades(self, obj):
        ctx = self._get_grade_context(obj)
        return {str(k): v for k, v in ctx['total_quarter_grades'].items()}

    def get_cumulative_subject_grades(self, obj):
        ctx = self._get_grade_context(obj)
        return ctx['cumulative_subject_grades']

    def get_student_total_grade(self, obj):
        ctx = self._get_grade_context(obj)
        return ctx['student_total_grade']

    def get_parents(self, obj):
        return [
            {
                'id': parent.id,
                'user_id': parent.user_id,
                'full_name': parent.user.get_full_name() or parent.user.username,
                'phone_number': parent.user.phone_number,
                'email': parent.user.email or None,
            }
            for parent in obj.parent.all()
        ]

    def get_psychological_states(self, obj):
        states = PsychologicalState.objects.filter(
            student=obj
        ).select_related('added_by').order_by('name', '-time_added')

        seen = set()
        latest_states = []
        history = {}
        for state in states:
            if state.name not in seen:
                seen.add(state.name)
                latest_states.append(state)
                history[state.name] = []
            else:
                history[state.name].append(state)

        _record = psychological_state_record

        return {
            'current': [_record(s) for s in latest_states],
            'history': {
                name: list(reversed(
                    [_record(latest_states[i])]
                    + [_record(h) for h in history[name]]
                ))
                for i, name in enumerate(
                    s.name for s in latest_states
                )
            },
        }


class StudentProfileUpdateSerializer(serializers.Serializer):
    email = serializers.EmailField(required=False)
    first_name = serializers.CharField(required=False)
    last_name = serializers.CharField(required=False)
    phone_number = serializers.CharField(required=False, allow_blank=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    address = serializers.CharField(required=False, allow_blank=True)
    school_group = serializers.IntegerField(required=False, allow_null=True)
    class_group = serializers.IntegerField(required=False, allow_null=True)
    medical_features = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )


# ── Teacher serializers ──

class TeacherListSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)

    class Meta:
        model = Teacher
        fields = [
            'id', 'user', 'gender', 'academic_degree',
            'employment_type', 'occupation', 'working_hours',
        ]


class AdminTeacherListSerializer(TeacherListSerializer):
    last_seen_at = serializers.DateTimeField(source='user.last_seen_at', read_only=True)

    class Meta(TeacherListSerializer.Meta):
        fields = [*TeacherListSerializer.Meta.fields, 'last_seen_at']


class TeacherDetailSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    assignments = serializers.SerializerMethodField()
    subjects = serializers.SerializerMethodField()

    class Meta:
        model = Teacher
        fields = [
            'id', 'user', 'gender', 'academic_degree',
            'employment_type', 'occupation', 'working_hours',
            'assignments', 'subjects',
        ]

    def get_assignments(self, obj):
        assignments = TeachingAssignment.objects.filter(
            teacher=obj, quarter__isnull=False,
        ).select_related(
            'offering', 'offering__subject', 'offering__class_group',
        )
        return TeachingAssignmentSerializer(assignments, many=True).data

    def get_subjects(self, obj):
        subject_ids = TeachingAssignment.objects.filter(
            teacher=obj, quarter__isnull=False,
        ).values_list('offering__subject_id', flat=True).distinct()
        subjects = Subject.objects.filter(id__in=subject_ids)
        return SubjectSerializer(subjects, many=True).data


class TeacherProfileUpdateSerializer(serializers.Serializer):
    email = serializers.EmailField(required=False)
    first_name = serializers.CharField(required=False)
    last_name = serializers.CharField(required=False)
    phone_number = serializers.CharField(required=False, allow_blank=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    address = serializers.CharField(required=False, allow_blank=True)
    gender = serializers.ChoiceField(choices=Teacher.GENDER_CHOICES, required=False)
    academic_degree = serializers.CharField(required=False, allow_blank=True)
    employment_type = serializers.ChoiceField(
        choices=Teacher.EMPLOYMENT_TYPE_CHOICES, required=False
    )
    occupation = serializers.CharField(required=False, allow_blank=True)


# ── Subject serializers ──

class SubjectCreateSerializer(serializers.Serializer):
    name = serializers.CharField()
    language_group = serializers.ChoiceField(choices=Subject.LANGUAGE_CHOICES)
    status = serializers.ChoiceField(choices=Subject.STATUS_CHOICES, default='active')
    academic_year = serializers.PrimaryKeyRelatedField(
        queryset=AcademicYear.objects, required=False, allow_null=True
    )
    class_groups = serializers.PrimaryKeyRelatedField(
        queryset=ClassGroup.objects, many=True, required=False
    )

    def create(self, validated_data):
        academic_year = validated_data.pop('academic_year', None)
        class_groups = validated_data.pop('class_groups', [])
        user = self.context['request'].user

        # Subject is a tenant root — it cannot derive a school from a parent,
        # so it takes the creator's. Superusers have none, in which case the
        # school is inferred from the classes the subject is being offered to.
        school_id = user.school_id
        if school_id is None and class_groups:
            school_id = class_groups[0].school_id
        subject = Subject.objects.create(
            added_by=user, school_id=school_id, **validated_data
        )

        offerings_created = 0
        if academic_year and class_groups:
            for class_group in class_groups:
                offering, created = SubjectOffering.objects.get_or_create(
                    subject=subject,
                    class_group=class_group,
                )
                if created:
                    offerings_created += 1
                    if user.is_teacher():
                        try:
                            teacher = Teacher.objects.get(user=user)
                            TeachingAssignment.objects.get_or_create(
                                offering=offering,
                                teacher=teacher,
                                defaults={
                                    'role': 'primary',
                                    'quarter': None,
                                },
                            )
                        except Teacher.DoesNotExist:
                            # Deliberately silent, unlike the other four: `user`
                            # here is request.user, not a client-supplied id, so
                            # this cannot be a cross-school lookup. A Teacher-group
                            # user without a Teacher profile is a data defect that
                            # must not block creating the subject.
                            pass

        subject._offerings_created = offerings_created
        return subject


def _is_teacher_only(user):
    """A teacher who is not also acting as admin/supervisor/principal.

    Inside an API request the active role is exactly one, so this is just
    "the active role is teacher". Outside one it falls back to groups, and
    an admin who also sits in Teacher keeps the whole-subject view.
    """
    from core.permissions import is_admin_role, is_teacher_role
    return is_teacher_role(user) and not is_admin_role(user)


def _teacher_offerings(user, offerings, quarter):
    """The offerings among `offerings` that `user` teaches.

    With `quarter`, only an assignment in that quarter counts: a teacher who
    takes 7B from Q3 does not teach it in Q1.
    """
    assignments = TeachingAssignment.objects.filter(
        teacher__user=user,
        offering__in=offerings,
        quarter__isnull=False,
    )
    if quarter is not None:
        assignments = assignments.filter(quarter=quarter)
    taught = set(assignments.values_list('offering_id', flat=True))
    return [offering for offering in offerings if offering.id in taught]


class SubjectDetailSerializer(serializers.ModelSerializer):
    added_by = UserSerializer(read_only=True)
    offerings = serializers.SerializerMethodField()
    students_count = serializers.SerializerMethodField()
    lessons_count = serializers.SerializerMethodField()
    primary_teacher = serializers.SerializerMethodField()

    class Meta:
        model = Subject
        fields = [
            'id', 'name', 'language_group', 'status', 'added_by',
            'offerings', 'students_count', 'lessons_count', 'primary_teacher',
        ]

    def _get_context(self, obj):
        if hasattr(self, '_detail_cache'):
            return self._detail_cache

        from apps.lesson.models import Lesson

        current_year = AcademicYear.objects.filter(is_active=True).first()
        if not current_year:
            current_year = AcademicYear.objects.order_by('-year').first()

        offerings = list(
            SubjectOffering.objects.filter(
                subject=obj, class_group__academic_year=current_year
            ).select_related('class_group')
        ) if current_year else []

        # `primary_teacher` keeps reading the subject's offerings as a whole;
        # only the counts and the offering list narrow to the caller.
        all_offerings = offerings
        quarter = self.context.get('quarter')
        request = self.context.get('request')
        if request is not None and _is_teacher_only(request.user):
            offerings = _teacher_offerings(request.user, offerings, quarter)

        student_ids_seen = set()
        students = []
        for offering in offerings:
            enrollments = Enrollment.objects.filter(
                class_group=offering.class_group,
                class_group__academic_year_id=offering.academic_year_id,
                status='active',
            ).select_related('student', 'student__user')
            for e in enrollments:
                if e.student.id not in student_ids_seen:
                    student_ids_seen.add(e.student.id)
                    students.append(e.student)

        # `quarter` (set by SubjectDetailAPIView) narrows the lesson count and
        # the primary teacher to that quarter; offerings and students are
        # year-long and stay as they are.
        lessons = Lesson.objects.filter(offering__in=offerings)
        if quarter is not None:
            lessons = lessons.filter(quarter=quarter)
        total_lessons = list(lessons)

        primary_teacher = None
        if all_offerings and quarter is not None:
            assignment = all_offerings[0].teaching_assignments.filter(
                role='primary', quarter=quarter,
            ).select_related('teacher').order_by('-id').first()
            primary_teacher = assignment.teacher if assignment else None
        elif all_offerings:
            primary_teacher = all_offerings[0].get_primary_teacher()

        self._detail_cache = {
            'offerings': offerings,
            'students': students,
            'total_lessons': total_lessons,
            'primary_teacher': primary_teacher,
        }
        return self._detail_cache

    def get_offerings(self, obj):
        ctx = self._get_context(obj)
        return SubjectOfferingSerializer(ctx['offerings'], many=True).data

    def get_students_count(self, obj):
        ctx = self._get_context(obj)
        return len(ctx['students'])

    def get_lessons_count(self, obj):
        ctx = self._get_context(obj)
        return len(ctx['total_lessons'])

    def get_primary_teacher(self, obj):
        ctx = self._get_context(obj)
        teacher = ctx['primary_teacher']
        if teacher:
            return TeacherListSerializer(teacher).data
        return None


class SubjectStatusSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=['archive', 'activate', 'plan'])


# ── Dashboard ──

class DashboardStatsSerializer(serializers.Serializer):
    total_students = serializers.IntegerField()
    total_teachers = serializers.IntegerField()
    total_classes = serializers.IntegerField()


# ── Psychological State ──

def psychological_state_record(state):
    """One psychological state as the student payloads show it: embedded in
    the detail view and listed by students/<pk>/psychological-states/."""
    return {
        'id': state.id,
        'name': state.name,
        'score': state.score,
        'comment': state.comment or '',
        'added_by': (
            state.added_by.get_full_name() or state.added_by.username
        ) if state.added_by else '',
        'time_added': state.time_added.isoformat() if state.time_added else None,
    }


class StudentOverviewQuerySerializer(serializers.Serializer):
    quarter = serializers.IntegerField(min_value=1, max_value=4, required=False)


class PsychologicalStateCreateSerializer(serializers.Serializer):
    state_name = serializers.CharField()
    comment = serializers.CharField(required=False, allow_blank=True)
    score = serializers.IntegerField(min_value=1, max_value=5)


class PsychologicalStateTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = PsychologicalStateTemplates
        fields = ['id', 'name', 'comment']


# ── Student Self-Service ──

class StudentMySubjectSerializer(serializers.Serializer):
    offering_id = serializers.IntegerField()
    subject_id = serializers.IntegerField()
    subject_name = serializers.CharField()
    language = serializers.CharField()
    teacher = serializers.DictField(allow_null=True)
    class_group_name = serializers.CharField()
    student_grade = serializers.FloatField()
    quarter_grades = serializers.DictField()


class StudentMyTeacherSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    full_name = serializers.CharField()
    avatar = serializers.CharField(allow_null=True)
    email = serializers.CharField()
    subjects = serializers.ListField(child=serializers.CharField())


class StudentClassmateSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    full_name = serializers.CharField()
    avatar = serializers.CharField(allow_null=True)
    email = serializers.CharField()
    student_total_grade = serializers.FloatField()


# ── Parent Self-Service ──

class ParentChildSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    user_id = serializers.IntegerField()
    full_name = serializers.CharField()
    avatar = serializers.CharField(allow_null=True)
    class_group_name = serializers.CharField(allow_null=True)
    school_group = serializers.CharField(allow_null=True)
    student_total_grade = serializers.FloatField(allow_null=True)
    quarter_grades = serializers.DictField(child=serializers.FloatField(allow_null=True))


class ParentChildDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    user_id = serializers.IntegerField()
    full_name = serializers.CharField()
    avatar = serializers.CharField(allow_null=True)
    email = serializers.CharField()
    phone_number = serializers.CharField(allow_null=True)
    class_group_name = serializers.CharField(allow_null=True)
    school_group = serializers.CharField(allow_null=True)
    student_total_grade = serializers.FloatField()
    quarter_grades = serializers.DictField()
    subjects = serializers.ListField()


class ParentTeacherDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    full_name = serializers.CharField()
    avatar = serializers.CharField(allow_null=True)
    email = serializers.CharField()
    subjects = serializers.ListField(child=serializers.CharField())
    children = serializers.ListField(child=serializers.CharField())


class ParentChildBriefSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(source='user')
    avatar = serializers.SerializerMethodField()

    class Meta:
        model = Student
        fields = ['id', 'full_name', 'avatar']

    def get_avatar(self, obj):
        if not obj.user.avatar:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.user.avatar.url)
        return obj.user.avatar.url


class ParentTeacherBriefSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(source='user')
    avatar = serializers.SerializerMethodField()
    email = serializers.EmailField(source='user.email')

    class Meta:
        model = Teacher
        fields = ['id', 'full_name', 'avatar', 'email', 'occupation']

    def get_avatar(self, obj):
        if not obj.user.avatar:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.user.avatar.url)
        return obj.user.avatar.url


class CommentSerializer(serializers.Serializer):
    topic_title = serializers.CharField()
    comment = serializers.CharField(allow_null=True)


class ParentChildLessonSerializer(serializers.Serializer):
    lesson_id = serializers.IntegerField()
    lesson_title = serializers.CharField()
    lesson_date = serializers.DateField()
    order = serializers.IntegerField()
    quarter = serializers.IntegerField()
    status = serializers.CharField()
    earned_points = serializers.FloatField(allow_null=True)
    comments = CommentSerializer(allow_null=True, many=True)


class ParentChildSubjectDetailSerializer(serializers.Serializer):
    child = ParentChildBriefSerializer()
    teacher = ParentTeacherBriefSerializer()
    subject_id = serializers.IntegerField(source='subject.id')
    subject_name = serializers.CharField(source='subject.name')
    language_group = serializers.CharField(source='subject.language_group')
    status = serializers.CharField(source='subject.status')
    class_group_name = serializers.CharField(source='class_group')
    academic_year = serializers.CharField(source='class_group.academic_year')
    cumulative_grade = serializers.SerializerMethodField()
    quarter_grades = serializers.SerializerMethodField()
    lessons = serializers.SerializerMethodField()

    def _get_quarter_grades(self, obj):
        if hasattr(self, '_quarter_grades_cache'):
            return self._quarter_grades_cache

        grades_map = Lesson.calculate_grades_bulk(
            obj.get('lessons'),
            [obj.get('child')]
        ) if obj.get('lessons') else {}

        self._quarter_grades_cache = {}
        for quarter in [1, 2, 3, 4]:
            self._quarter_grades_cache[quarter] = {}

            quarter_lessons = [l for l in obj.get('lessons') if l.quarter == quarter]
            if quarter_lessons:
                lesson_grades = [grades_map.get((l.id, obj.get('child').id), 0) for l in quarter_lessons]
                grade = sum(lesson_grades) / len(lesson_grades)
            else:
                grade = 0
            self._quarter_grades_cache[quarter] = grade

        return self._quarter_grades_cache

    def get_cumulative_grade(self, obj):
        grades = self._get_quarter_grades(obj)
        total = sum(grades[q] for q in [1, 2, 3, 4])
        return round(total / 4, 1)

    def get_quarter_grades(self, obj):
        return self._get_quarter_grades(obj)

    def get_lessons(self, obj):
        student = obj.get('child')
        lessons = obj.get('lessons')

        all_topic_grades = TopicGrade.objects.filter(
            topic__lesson__in=lessons,
            student=obj.get('child'),
        ).values('topic_id', 'grade', 'comment', 'comment_selected', 'topic__lesson_id', 'topic__title')

        grades_map = {}
        topic_grades_by_lesson = {}
        for tg in all_topic_grades:
            grades_map[(tg['topic_id'], tg['topic__lesson_id'])] = tg['grade']
            lesson_map = topic_grades_by_lesson.setdefault(tg['topic__lesson_id'], {})
            lesson_map[tg['topic_id']] = {
                'grade': tg['grade'],
                'comment': tg['comment'] or '',
                'comment_selected': tg['comment_selected'],
            }

        # Subtopic ids per parent topic for comment aggregation
        parent_topics = Topic.objects.filter(
            lesson__in=lessons, parent__isnull=True
        ).prefetch_related('subtopics')
        topic_subtopic_ids = {
            t.id: [s.id for s in t.subtopics.all()] for t in parent_topics
        }
        topic_titles = { t.id: t.title for t in parent_topics }

        result = {}
        bulk_grades = Lesson.calculate_grades_bulk(lessons, [student])
        for lesson in lessons:
            key = str(lesson.id)
            result[key] = {
                'grade_total': round(bulk_grades[(lesson.id, student.id)], 1),
            }
            per_topic = topic_grades_by_lesson.get(lesson.id, {})
            result[key].update({str(k): v for k, v in per_topic.items()})
            # Resolve comment display for parent topics that have subtopics
            comments = []
            for topic_id, subtopic_ids in topic_subtopic_ids.items():
                entry = result[key].get(str(topic_id))
                if not isinstance(entry, dict):
                    continue
                selected_sub_comment = None

                if not subtopic_ids:
                    selected_sub_comment = per_topic.get(topic_id, {}).get('comment', '')
                for sub_id in subtopic_ids:
                    sub_entry = per_topic.get(sub_id, {})
                    if sub_entry.get('comment_selected') and sub_entry.get('comment'):
                        selected_sub_comment = sub_entry['comment']
                        break
                if selected_sub_comment:
                    entry['comment'] = selected_sub_comment
                elif not entry.get('comment'):
                    sub_comments = [
                        per_topic[sub_id]['comment']
                        for sub_id in subtopic_ids
                        if per_topic.get(sub_id, {}).get('comment')
                    ]
                    if sub_comments:
                        entry['comment'] = '. '.join(sub_comments)
                comments.append({"topic_title": topic_titles.get(topic_id, ""), "comment": entry['comment']})
            result[key]["comment_total"] = comments

        data = [
            {
                "lesson_id": lesson.id,
                "lesson_title": lesson.title,
                "lesson_date": lesson.date,
                "order": lesson.order,
                "quarter": lesson.quarter,
                "status": lesson.status,
                "earned_points": result[str(lesson.id)].get('grade_total', None),
                "comments": result[str(lesson.id)].get('comment_total', [])
            }
            for lesson in lessons
        ]
        return ParentChildLessonSerializer(data, many=True).data


# ── Subject assignments & grades ──

class AssignmentCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = AssignmentCategory
        fields = ['id', 'code', 'name']
        read_only_fields = fields


def _category_field(**kwargs):
    """`category` on the wire is the category's code, as it was before 0005."""
    return serializers.SlugRelatedField(
        slug_field='code', queryset=AssignmentCategory.objects.all(), **kwargs,
    )


#: Homework.max_grade is capped at 100; a homework-category assignment is a
#: Homework, so it carries the same cap.
HOMEWORK_MAX_GRADE = 100


def _check_homework_max_grade(category, max_grade):
    if category is None or category.code != AssignmentCategory.HOMEWORK:
        return
    if max_grade is None:
        raise serializers.ValidationError({
            'max_grade': 'A homework assignment needs a max_grade.'
        })
    if max_grade > HOMEWORK_MAX_GRADE:
        raise serializers.ValidationError({
            'max_grade': f'Homework max_grade cannot exceed {HOMEWORK_MAX_GRADE}.'
        })


def _max_grade_field(**kwargs):
    return serializers.IntegerField(
        min_value=1, allow_null=True,
        help_text='Highest grade possible, or null for comment-only work: '
                  'its grades then carry comments and no mark. Category '
                  '"homework" needs a number.',
        **kwargs,
    )


def _quarter_field(required):
    return serializers.IntegerField(
        min_value=1, max_value=4, required=required,
        help_text='Quarter, 1-4. Never derived from `date`. '
                  + ('Required.' if required else 'Omit it to keep the stored one.'),
    )


class SubjectAssignmentSerializer(serializers.ModelSerializer):
    """Read payload for an assignment, flattened enough to render a list."""
    category = serializers.SlugRelatedField(slug_field='code', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True)
    offering_id = serializers.IntegerField(read_only=True)
    subject_id = serializers.IntegerField(source='offering.subject_id', read_only=True)
    subject_name = serializers.CharField(source='offering.subject.name', read_only=True)
    class_group_id = serializers.IntegerField(source='offering.class_group_id', read_only=True)
    class_group_name = serializers.SerializerMethodField()
    academic_year_id = serializers.IntegerField(source='offering.academic_year_id', read_only=True)
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = SubjectAssignment
        fields = [
            'id', 'title', 'category', 'category_name', 'max_grade', 'date',
            'quarter', 'detail_id', 'is_active', 'offering_id',
            'subject_id', 'subject_name',
            'class_group_id', 'class_group_name',
            'academic_year_id', 'created_at',
            'can_edit',
        ]
        read_only_fields = fields

    def get_class_group_name(self, obj):
        class_group = obj.offering.class_group
        return f"{class_group.grade_level}{class_group.letter}"

    def get_can_edit(self, obj):
        request = self.context.get('request')
        return bool(request and request_can_write(
            request, obj.offering, obj.quarter,
        ))


class SubjectAssignmentCreateSerializer(serializers.ModelSerializer):
    """
    Create payload. `offering` is required and checked against the caller's
    TeachingAssignment in the view — a serializer has no business deciding
    whose subject this is.

    Category `homework` does not go through `save()`: the view creates the
    Homework, whose own save() creates this assignment (spec 0005).
    """
    offering = ScopedPrimaryKeyRelatedField(
        SubjectOffering,
        select_related=('subject', 'class_group', 'class_group__grade_level', 'class_group__academic_year',),
    )
    title = serializers.CharField()
    max_grade = _max_grade_field()
    category = _category_field(
        required=False,
        help_text='Category code, from GET assignment-categories/. Defaults to "lesson". '
                  '"homework" also creates the Homework.',
    )
    date = serializers.DateField(
        help_text='The day this assignment took place, YYYY-MM-DD.',
    )
    quarter = _quarter_field(required=True)
    is_active = serializers.BooleanField(
        required=False, default=True,
        help_text='False keeps it a draft, hidden from students and parents.',
    )

    class Meta:
        model = SubjectAssignment
        fields = ['offering', 'title', 'category', 'max_grade', 'date', 'quarter', 'is_active']

    def validate(self, attrs):
        if attrs.get('category') is None:
            attrs['category'] = AssignmentCategory.default()
        _check_homework_max_grade(attrs['category'], attrs.get('max_grade'))
        return attrs


class SubjectAssignmentWriteSerializer(serializers.ModelSerializer):
    """
    Update payload. The offering stays fixed: moving an assignment to another
    class would silently invalidate the grades already hanging off it, so that
    means creating it there instead. For the same reason the category cannot
    move into or out of one with a detail model (homework).
    """
    title = serializers.CharField(required=False)
    max_grade = _max_grade_field(required=False)
    category = _category_field(required=False)
    date = serializers.DateField(
        required=False,
        help_text='The day this assignment took place, YYYY-MM-DD.',
    )
    quarter = _quarter_field(required=False)
    is_active = serializers.BooleanField(required=False)

    class Meta:
        model = SubjectAssignment
        fields = ['title', 'category', 'max_grade', 'date', 'quarter', 'is_active']

    def validate_category(self, category):
        current = self.instance.category if self.instance is not None else None
        if current is not None and category != current and (
            current.detail_model is not None or category.detail_model is not None
        ):
            raise serializers.ValidationError(
                f'Cannot change category from "{current.code}" to "{category.code}". '
                f'Delete the assignment and create it again instead.'
            )
        return category

    def validate(self, attrs):
        category = attrs.get('category') or getattr(self.instance, 'category', None)
        max_grade = attrs.get('max_grade', getattr(self.instance, 'max_grade', None))
        _check_homework_max_grade(category, max_grade)
        return attrs

    def validate_max_grade(self, max_grade):
        """
        Lowering the ceiling under grades already given would corrupt them, and
        making the work comment-only would leave marks it no longer allows.
        """
        if self.instance is None:
            return max_grade
        highest = self.instance.grades.aggregate(top=Max('grade'))['top']
        if highest is not None and max_grade is None:
            raise serializers.ValidationError(
                'Grades are already recorded for this assignment, so it cannot '
                'become comment-only. Clear them first.'
            )
        if highest is not None and max_grade < highest:
            raise serializers.ValidationError(
                f'A grade of {highest} is already recorded for this assignment, '
                f'so max_grade cannot drop below it.'
            )
        return max_grade


class SubjectGradeSerializer(serializers.ModelSerializer):
    """
    A grade with enough of its assignment inlined that a client never has to
    fetch the assignment separately to display the row.
    """
    student_user_id = serializers.IntegerField(source='student.user_id', read_only=True)
    student_name = serializers.CharField(source='student.user.get_full_name', read_only=True)
    assignment = SubjectAssignmentSerializer(read_only=True)
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = SubjectGrade
        fields = [
            'id', 'assignment', 'student', 'student_user_id', 'student_name',
            'grade', 'comments', 'created_at',
            'can_edit',
        ]
        read_only_fields = fields

    def get_can_edit(self, obj):
        request = self.context.get('request')
        return bool(request and request_can_write(
            request, obj.assignment.offering, obj.assignment.quarter,
        ))


class OfferingGradebookGradeSerializer(serializers.ModelSerializer):
    """One grade nested under its assignment — the assignment is the parent row."""
    student_user_id = serializers.IntegerField(source='student.user_id', read_only=True)
    student_name = serializers.CharField(source='student.user.get_full_name', read_only=True)

    class Meta:
        model = SubjectGrade
        fields = [
            'id', 'student', 'student_user_id', 'student_name',
            'grade', 'comments', 'created_at',
        ]
        read_only_fields = fields


class SubjectAssignmentWithGradesSerializer(SubjectAssignmentSerializer):
    """
    An assignment with its grades inlined (spec 0009).

    Reads `visible_grades`, which the view prefetches through the caller's own
    grade_queryset — never `assignment.grades.all()`, which would hand a
    student their classmates' marks.
    """
    grades = OfferingGradebookGradeSerializer(
        source='visible_grades', many=True, read_only=True,
    )

    class Meta(SubjectAssignmentSerializer.Meta):
        fields = SubjectAssignmentSerializer.Meta.fields + ['grades']
        read_only_fields = fields


class SubjectGradeWriteSerializer(serializers.ModelSerializer):
    """
    Create / update payload for a single grade. The assignment comes from the
    URL, never the body, so a teacher cannot move a grade to someone else's
    assignment by editing it.

    Both `grade` and `comments` are optional and nullable: a row may carry a
    mark with no comment, a comment with no mark yet, or neither — an empty
    placeholder for a student who has not been marked. Sending `null` clears a
    value that was set before.
    """
    student = ScopedPrimaryKeyRelatedField(
        Student,
        select_related=('user',),
        help_text='Student profile id of the student being graded.',
    )
    grade = serializers.IntegerField(
        min_value=0, required=False, allow_null=True,
        help_text='Points awarded, or null for "not graded yet". Always '
                  'null on a comment-only assignment (max_grade null).',
    )
    comments = serializers.CharField(
        required=False, allow_null=True, allow_blank=True,
        help_text='Free-text comment for the student.',
    )

    class Meta:
        model = SubjectGrade
        fields = ['student', 'grade', 'comments']

    def validate_student(self, student):
        """The student must be actively enrolled in the assignment's class group."""
        offering = self.context['assignment'].offering
        enrolled = Enrollment.objects.filter(
            student=student,
            class_group=offering.class_group,
            class_group__academic_year_id=offering.academic_year_id,
            status='active',
        ).exists()
        if not enrolled:
            raise serializers.ValidationError(
                'This student is not enrolled in the class group of this assignment.'
            )
        return student

    def validate_grade(self, grade):
        """
        min_value on the field already rejects negatives; null means the work
        is simply not marked yet, so there is no ceiling to check against.
        Comment-only work (max_grade null) takes no grade at all.
        """
        assignment = self.context['assignment']
        if grade is not None and not assignment.is_gradable:
            raise serializers.ValidationError(
                'This assignment is comment-only, so grade must be null.'
            )
        if grade is not None and grade > assignment.max_grade:
            raise serializers.ValidationError(
                f'Grade cannot exceed the maximum of {assignment.max_grade}.'
            )
        return grade

    def validate(self, attrs):
        """One grade per student per assignment."""
        assignment = self.context['assignment']
        student = attrs.get('student', getattr(self.instance, 'student', None))

        duplicate = SubjectGrade.objects.filter(assignment=assignment, student=student)
        if self.instance is not None:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if duplicate.exists():
            raise serializers.ValidationError(
                'This student is already graded for this assignment.'
            )
        return attrs


# ── Quarter grades ──

class QuarterGradeSerializer(serializers.ModelSerializer):
    """
    Read payload for one student's final mark in one subject for one quarter.

    The offering is flattened the same way assignments are, so a client can
    render "Math 7A, Q2: 4" without a second request.
    """
    student_user_id = serializers.IntegerField(source='student.user_id', read_only=True)
    student_name = serializers.CharField(source='student.user.get_full_name', read_only=True)
    offering_id = serializers.IntegerField(read_only=True)
    subject_id = serializers.IntegerField(source='offering.subject_id', read_only=True)
    subject_name = serializers.CharField(source='offering.subject.name', read_only=True)
    class_group_id = serializers.IntegerField(source='offering.class_group_id', read_only=True)
    class_group_name = serializers.SerializerMethodField()
    academic_year_id = serializers.IntegerField(source='offering.academic_year_id', read_only=True)
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = QuarterGrade
        fields = [
            'id', 'quarter', 'grade',
            'student', 'student_user_id', 'student_name',
            'offering_id', 'subject_id', 'subject_name',
            'class_group_id', 'class_group_name',
            'academic_year_id', 'created_at',
            'can_edit',
        ]
        read_only_fields = fields

    def get_class_group_name(self, obj):
        class_group = obj.offering.class_group
        return f"{class_group.grade_level}{class_group.letter}"

    def get_can_edit(self, obj):
        request = self.context.get('request')
        return bool(request and request_can_write(
            request, obj.offering, obj.quarter,
        ))


class QuarterGradeBulkSerializer(serializers.Serializer):
    """
    POST / PATCH offerings/<offering_id>/quarter-grades/ payload (spec 0008).

    `grades` maps a Student profile id to the mark for `quarter`. The whole
    payload is validated before anything is written, so a teacher sees every
    problem with the class at once and the write is all-or-nothing.

    Context: `offering`, and `mode` — 'create' refuses students already graded
    for the quarter, 'update' refuses students who are not.
    """
    quarter = serializers.IntegerField(min_value=1, max_value=4)
    grades = serializers.DictField(
        child=serializers.IntegerField(min_value=2, max_value=5),
        allow_empty=False,
        help_text='{"<student profile id>": grade}, grade 2–5.',
    )

    def validate(self, attrs):
        offering = self.context['offering']
        grades = _student_id_keys(attrs['grades'])

        errors = {
            student_id: ['This student is not enrolled in the class group of this offering.']
            for student_id in grades.keys() - _enrolled_student_ids(offering, grades)
        }

        graded = set(QuarterGrade.objects.filter(
            offering=offering, quarter=attrs['quarter'], student_id__in=grades,
        ).values_list('student_id', flat=True))
        if self.context['mode'] == 'create':
            clash, message = graded, (
                f"This student already has a grade for quarter {attrs['quarter']} "
                f'in this subject — change it with PATCH instead.'
            )
        else:
            clash, message = grades.keys() - graded, (
                f"This student has no grade for quarter {attrs['quarter']} "
                f'in this subject — record it with POST instead.'
            )
        for student_id in clash:
            errors.setdefault(student_id, []).append(message)

        if errors:
            raise serializers.ValidationError(
                {'grades': {str(k): v for k, v in sorted(errors.items())}}
            )
        attrs['grades'] = grades
        return attrs


class QuarterGradeBulkDeleteSerializer(serializers.Serializer):
    """
    DELETE offerings/<offering_id>/quarter-grades/ payload (spec 0008).

    Every listed student must have a grade for the quarter; otherwise nothing
    is deleted, so a typo in one id cannot half-apply the request.
    """
    quarter = serializers.IntegerField(min_value=1, max_value=4)
    students = serializers.ListField(
        child=serializers.IntegerField(), allow_empty=False,
        help_text='Student profile ids whose grade for the quarter is removed.',
    )

    def validate(self, attrs):
        student_ids = set(attrs['students'])
        graded = set(QuarterGrade.objects.filter(
            offering=self.context['offering'], quarter=attrs['quarter'],
            student_id__in=student_ids,
        ).values_list('student_id', flat=True))

        missing = sorted(student_ids - graded)
        if missing:
            raise serializers.ValidationError({'students': [
                f"No grade for quarter {attrs['quarter']} in this subject "
                f'for student(s): {", ".join(map(str, missing))}.'
            ]})
        attrs['students'] = student_ids
        return attrs


def _student_id_keys(grades):
    """JSON object keys are strings; the student ids behind them are ints."""
    parsed, bad = {}, {}
    for key, grade in grades.items():
        try:
            parsed[int(key)] = grade
        except (TypeError, ValueError):
            bad[str(key)] = ['Not a valid student id.']
    if bad:
        raise serializers.ValidationError({'grades': bad})
    return parsed


def _enrolled_student_ids(offering, student_ids):
    """Of `student_ids`, those actively enrolled in the offering's class for its year."""
    return set(Enrollment.objects.filter(
        student_id__in=student_ids,
        class_group=offering.class_group,
        class_group__academic_year_id=offering.academic_year_id,
        status='active',
    ).values_list('student_id', flat=True))
