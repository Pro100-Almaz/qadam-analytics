from datetime import timedelta

from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.authentication.models import Teacher
from apps.home.models import (
    AcademicYear, AssignmentCategory, SubjectAssignment, SubjectGrade, TeachingAssignment,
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


def count_attendance(rows, pairs, year, today, user_id):
    sessions = ScheduleSession.objects.filter(
        schedule__offering_id__in=rows, schedule__is_deleted=False,
    ).values_list('id', 'schedule__offering_id', 'schedule__quarter', 'weekday')
    windows = {}
    for session, offering, quarter, weekday in sessions:
        if (offering, quarter) not in pairs:
            continue
        metric = rows[offering]['attendance']
        start = getattr(year, f'q{quarter}_start')
        end = getattr(year, f'q{quarter}_end')
        if not start or not end or end < start:
            metric['missing_dates'] = True
            continue
        first = start + timedelta(days=(weekday - start.weekday()) % 7)
        last = min(end, today)
        if first <= last:
            metric['available'] += (last - first).days // 7 + 1
            windows[session] = (offering, first, last)

    marks = ScheduleAttendance.objects.filter(session_id__in=windows, date__lte=today).values_list(
        'session_id', 'date', 'marked_by_id',
    ).distinct()
    for session, day, author in marks.iterator():
        offering, first, last = windows[session]
        if first <= day <= last and day.weekday() == first.weekday():
            metric = rows[offering]['attendance']
            if author == user_id:
                metric['completed'] += 1
            elif author is None:
                metric['unknown_author'] = True


def count_grading(rows, pairs, today, user_id, category):
    assignments = SubjectAssignment.objects.filter(
        offering_id__in=rows, date__lte=today, max_grade__isnull=False, is_active=True,
    )
    if category:
        assignments = assignments.filter(category=category)
    offerings = {}
    for pk, offering, quarter in assignments.values_list('id', 'offering_id', 'quarter'):
        if (offering, quarter) in pairs:
            offerings[pk] = offering
            rows[offering]['grading']['available'] += 1

    live_grades = SubjectGrade.objects.filter(assignment_id__in=offerings, grade__isnull=False)
    grades = dict(live_grades.values_list('id', 'assignment_id'))
    history = SubjectGrade.history.filter(id__in=grades).order_by(
        'id', 'history_date', 'history_id',
    ).values_list('id', 'grade', 'history_user_id')
    previous = {}
    completed = set()
    for pk, grade, author in history.iterator():
        if grade is not None and grade != previous.get(pk):
            assignment = grades[pk]
            if author == user_id:
                completed.add(assignment)
            elif author is None:
                rows[offerings[assignment]]['grading']['unknown_author'] = True
        previous[pk] = grade
    for pk in grades.keys() - previous.keys():
        rows[offerings[grades[pk]]]['grading']['unknown_author'] = True
    for assignment in completed:
        rows[offerings[assignment]]['grading']['completed'] += 1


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
        if year is None:
            links = links.none()
        for link in links:
            offering = link.offering
            pairs.add((offering.pk, link.quarter))
            rows[offering.pk] = {
                'id': offering.pk, 'subject': offering.subject.name, 'class_group': offering.class_group.short_name,
                'attendance': counts(), 'grading': counts(),
            }
        today = timezone.localdate()
        count_attendance(rows, pairs, year, today, pk)
        count_grading(rows, pairs, today, pk, filters.validated_data.get('category'))
        overall = {}
        for key in ('attendance', 'grading'):
            metrics = [row[key] for row in rows.values()]
            overall[key] = {
                'available': sum(m['available'] for m in metrics),
                'completed': sum(m['completed'] for m in metrics),
                'missing_dates': any(m['missing_dates'] for m in metrics),
                'unknown_author': any(m['unknown_author'] for m in metrics),
            }
        return Response({
            'year': year.year if year else None, 'overall': overall,
            'rows': sorted(rows.values(), key=lambda row: (row['subject'], row['class_group'], row['id'])),
            'categories': list(AssignmentCategory.objects.values('code', 'name')),
        })
