from collections import defaultdict
from datetime import timedelta

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.authentication.models import Teacher
from apps.home.models import (
    AcademicYear, AssignmentCategory, Enrollment, SubjectAssignment, SubjectGrade, TeachingAssignment,
)
from apps.lesson.models import ScheduleAttendance, ScheduleSession
from core.permissions import IsAdminRole


class StatisticsFilters(serializers.Serializer):
    quarter = serializers.IntegerField(min_value=1, max_value=4, required=False)
    category = serializers.SlugRelatedField(
        slug_field='code', queryset=AssignmentCategory.objects.all(), required=False,
    )


def counts():
    return {'completed': 0, 'available': 0, 'missing_dates': False, 'unknown_author': False}


def load_enrollments(offering_groups, year_start):
    """Load dated memberships once for both metrics, including students who later left."""
    by_group = defaultdict(list)
    enrollments = Enrollment.objects.filter(
        Q(status='active') | Q(end_date__isnull=False),
        class_group_id__in=set(offering_groups.values()),
    ).order_by().values_list('class_group_id', 'student_id', 'start_date', 'end_date')
    for group, student, start, end in enrollments:
        by_group[group].append((student, start or year_start, end))
    return {offering: by_group[group] for offering, group in offering_groups.items()}


def roster_on(enrollments, day):
    return {
        student for student, start, end in enrollments
        if (start is None or start <= day) and (end is None or day < end)
    }


def count_attendance(rows, pairs, year, today, enrollments):
    sessions = ScheduleSession.objects.filter(
        schedule__offering_id__in=rows, schedule__is_deleted=False,
    ).values_list('id', 'schedule__offering_id', 'schedule__quarter', 'weekday')
    windows = {}
    for session, offering, quarter, weekday in sessions:
        if (offering, quarter) not in pairs:
            continue
        start = getattr(year, f'q{quarter}_start')
        end = getattr(year, f'q{quarter}_end')
        if not start or not end or end < start:
            rows[offering]['attendance']['missing_dates'] = True
            continue
        first = start + timedelta(days=(weekday - start.weekday()) % 7)
        last = min(end, today)
        if first <= last:
            windows[session] = (offering, first, last)

    if not windows:
        return
    earliest = min(first for offering, first, last in windows.values())
    marks = ScheduleAttendance.objects.filter(
        session_id__in=windows, date__range=(earliest, today),
        status__in=('present', 'absent'),
    ).order_by().values_list('session_id', 'date', 'student_id')
    marked_students = defaultdict(set)
    for session, day, student in marks.iterator():
        marked_students[session, day].add(student)

    for session, (offering, day, last) in windows.items():
        metric = rows[offering]['attendance']
        while day <= last:
            roster = roster_on(enrollments[offering], day)
            if roster:
                metric['available'] += 1
                if roster.issubset(marked_students.get((session, day), ())):
                    metric['completed'] += 1
            day += timedelta(weeks=1)


def count_grading(rows, pairs, today, enrollments, category):
    assignments = SubjectAssignment.objects.filter(
        offering_id__in=rows, date__lte=today, max_grade__isnull=False, is_active=True,
    )
    if category:
        assignments = assignments.filter(category=category)
    eligible = {}
    for pk, offering, quarter, day, threshold in assignments.values_list(
        'id', 'offering_id', 'quarter', 'date', 'category__fulfillment_threshold_percent',
    ):
        if (offering, quarter) in pairs:
            eligible[pk] = (offering, day, threshold)

    graded_students = defaultdict(set)
    grades = SubjectGrade.objects.filter(assignment_id__in=eligible, grade__isnull=False)
    for assignment, student in grades.order_by().values_list('assignment_id', 'student_id').iterator():
        graded_students[assignment].add(student)

    for assignment, (offering, day, threshold) in eligible.items():
        roster = roster_on(enrollments[offering], day)
        if roster:
            metric = rows[offering]['grading']
            metric['available'] += 1
            graded = roster.intersection(graded_students.get(assignment, ()))
            if len(graded) * 100 >= len(roster) * threshold:
                metric['completed'] += 1


class TeacherStatisticsAPIView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request, pk):
        teacher = get_object_or_404(Teacher.objects.all(), user_id=pk, user__school_id=request.user.school_id)
        filters = StatisticsFilters(data=request.query_params)
        filters.is_valid(raise_exception=True)
        year = AcademicYear.objects.filter(school_id=request.user.school_id, is_active=True).first()
        links = TeachingAssignment.objects.filter(
            teacher=teacher, offering__class_group__academic_year=year, quarter__isnull=False,
            offering__is_deleted=False, offering__class_group__is_deleted=False,
        ).select_related('offering__subject', 'offering__class_group__grade_level')
        if 'quarter' in filters.validated_data:
            links = links.filter(quarter=filters.validated_data['quarter'])
        rows = {}
        pairs = set()
        offering_groups = {}
        if year is None:
            links = links.none()
        for link in links:
            offering = link.offering
            offering_groups[offering.pk] = offering.class_group_id
            pairs.add((offering.pk, link.quarter))
            rows[offering.pk] = {
                'id': offering.pk, 'subject': offering.subject.name, 'class_group': offering.class_group.short_name,
                'attendance': counts(), 'grading': counts(),
            }
        today = timezone.localdate()
        enrollments = load_enrollments(offering_groups, year.q1_start if year else None)
        count_attendance(rows, pairs, year, today, enrollments)
        count_grading(rows, pairs, today, enrollments, filters.validated_data.get('category'))
        overall = {}
        for key in ('attendance', 'grading'):
            metrics = [row[key] for row in rows.values()]
            overall[key] = {
                'available': sum(m['available'] for m in metrics),
                'completed': sum(m['completed'] for m in metrics),
                'missing_dates': any(m['missing_dates'] for m in metrics),
                'unknown_author': False,
            }
        return Response({
            'year': year.year if year else None, 'overall': overall,
            'rows': sorted(rows.values(), key=lambda row: (row['subject'], row['class_group'], row['id'])),
            'categories': list(AssignmentCategory.objects.values('code', 'name')),
        })
