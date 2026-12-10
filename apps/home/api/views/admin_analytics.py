import re
from collections import defaultdict
from operator import itemgetter

from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.authentication.models import Teacher
from apps.home.models import (
    AcademicYear, AssignmentCategory, ClassGroup, Enrollment, SubjectAssignment, SubjectGrade, SubjectOffering,
)
from apps.lesson.api.analytics_attendance import by_month, counts, counts_from, tally
from apps.lesson.models import ScheduleAttendance, ScheduleSession
from core.permissions import IsAdminRole

from .teacher_statistics import (
    StatisticsFilters, add_metrics, empty_metrics, load_enrollments, offering_quarter_metrics,
    roster_on, session_window, teaching_links,
)


def ordering_field(default, *columns):
    choices = [prefix + column for column in columns for prefix in ('', '-')]
    return serializers.ChoiceField(choices=choices, default=default)


def page_number():
    return serializers.IntegerField(min_value=1, default=1)


def page_size():
    return serializers.IntegerField(min_value=1, max_value=100, default=10)


class ReportFilters(StatisticsFilters):
    page = page_number()
    page_size = page_size()


class FillFilters(ReportFilters):
    ordering = ordering_field('fill_rate', 'name', 'fill_rate')
    grading_ordering = ordering_field('fill_rate', 'name', 'fill_rate')
    grading_page = page_number()
    grading_page_size = page_size()
    search = serializers.CharField(required=False, allow_blank=True)


class AttendanceFilters(ReportFilters):
    ordering = ordering_field('-absent', 'name', 'attendance_rate', 'absent', 'recorded')


class ResultFilters(ReportFilters):
    ordering = ordering_field('subject', 'subject', 'class_group', 'mean_score', 'coverage')
    subject_id = serializers.IntegerField(min_value=1, required=False)
    class_id = serializers.IntegerField(min_value=1, required=False)


class WorkloadFilters(ReportFilters):
    ordering = ordering_field('-hours', 'name', 'hours', 'classes', 'offerings')


def sort_value(value):
    if isinstance(value, str):
        return tuple(int(part) if i % 2 else part for i, part in enumerate(re.split(r'(\d+)', value.casefold())))
    return value


def report_page(rows, filters, tie_fields, *, calculated=None, prefix=''):
    """Sort calculated metrics across the filtered report before taking a page."""
    ordering = filters[prefix + 'ordering']
    field = ordering.removeprefix('-')
    get_value = (calculated or {}).get(field, itemgetter(field))
    # Equal values retain a deterministic order across page requests.
    ordered = sorted(rows, key=lambda row: tuple(sort_value(row[k]) for k in tie_fields) + (row['id'],))
    measured, missing = [], []
    for row in ordered:
        value = get_value(row)
        if value is None:
            missing.append(row)
        else:
            measured.append((sort_value(value), row))
    measured.sort(key=lambda pair: pair[0], reverse=ordering.startswith('-'))
    size = filters[prefix + 'page_size']
    paginator = Paginator([row for _, row in measured] + missing, size)
    page = paginator.get_page(filters[prefix + 'page'])
    return {'rows': page.object_list, 'count': paginator.count, 'page': page.number, 'page_size': size}


class SchoolReport(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        filters = self.filter_class(data=request.query_params)
        filters.is_valid(raise_exception=True)
        school = request.user.school_id
        year = AcademicYear.objects.filter(school_id=school, is_active=True).first()
        report = self.report(school, year, filters.validated_data)
        return Response({'year': year.year if year else None, **report})


def teacher_rows(school):
    teachers = Teacher.objects.filter(user__school_id=school, user__is_deleted=False).select_related('user')
    return {
        teacher.pk: {'id': teacher.user_id, 'name': teacher.user.get_full_name() or teacher.user.username}
        for teacher in teachers.order_by('user__last_name', 'user__first_name', 'pk')
    }


def categories():
    return list(AssignmentCategory.objects.values('code', 'name'))


class TeacherFillRates(SchoolReport):
    filter_class = FillFilters

    def report(self, school, year, filters):
        teachers = teacher_rows(school)
        search = filters.get('search', '').casefold()
        if search:
            teachers = {pk: row for pk, row in teachers.items() if search in row['name'].casefold()}
        links = teaching_links(year, filters.get('quarter')).filter(teacher_id__in=teachers)
        parts = offering_quarter_metrics(links, year, filters.get('category'))
        for teacher in teachers.values():
            teacher.update(empty_metrics())
        for link in links:
            add_metrics(teachers[link.teacher_id], parts[link.offering_id, link.quarter])

        def metric_page(metric, prefix=''):
            def fill_rate(row):
                value = row[metric]
                if value['available'] and not value['missing_dates']:
                    return value['completed'] / value['available']
                return None

            return report_page(teachers.values(), filters, ('name',), calculated={'fill_rate': fill_rate}, prefix=prefix)

        return {**metric_page('attendance'), 'grading': metric_page('grading', 'grading_'), 'categories': categories()}


class StudentAttendance(SchoolReport):
    filter_class = AttendanceFilters

    def report(self, school, year, filters):
        groups = ClassGroup.objects.filter(school_id=school, academic_year=year).select_related('grade_level')
        if year is None:
            return {**report_page([], filters, ('name',)), 'months': []}
        # The class overview includes the currently enrolled roster of the schedule's class.
        membership = Enrollment.objects.filter(
            class_group_id=OuterRef('session__schedule__class_group_id'), student_id=OuterRef('student_id'),
            status='active',
        )
        marks = ScheduleAttendance.objects.filter(session__schedule__class_group__in=groups).filter(Exists(membership))
        if filters.get('quarter'):
            marks = marks.filter(session__schedule__quarter=filters['quarter'])
        per_group = {
            row['session__schedule__class_group_id']: counts_from(row)
            for row in tally(marks, 'session__schedule__class_group_id')
        }
        rows = [
            {'id': group.pk, 'name': group.short_name, **per_group.get(group.pk, counts())}
            for group in groups
        ]
        return {**report_page(rows, filters, ('name',)), 'months': by_month(marks)}


class AssignmentResults(SchoolReport):
    filter_class = ResultFilters

    def report(self, school, year, filters):
        if year is None:
            return {**report_page([], filters, ('subject', 'class_group')), 'categories': categories(),
                    'subjects': [], 'classes': []}
        offerings = SubjectOffering.objects.filter(
            school_id=school, class_group__academic_year=year, class_group__is_deleted=False,
        ).select_related('subject', 'class_group__grade_level')
        rows = {
            offering.pk: {
                'id': offering.pk, 'subject_id': offering.subject_id, 'subject': offering.subject.name,
                'class_id': offering.class_group_id, 'class_group': offering.class_group.short_name,
                'graded': 0, 'possible': 0, 'mean_score': None,
            } for offering in offerings
        }

        def options(id_field, label_field):
            labels = {row[id_field]: row[label_field] for row in rows.values()}
            ids = sorted(labels, key=lambda pk: (sort_value(labels[pk]), pk))
            return [{'value': pk, 'label': labels[pk]} for pk in ids]

        subjects, classes = options('subject_id', 'subject'), options('class_id', 'class_group')
        for field in ('subject_id', 'class_id'):
            if field in filters:
                rows = {pk: row for pk, row in rows.items() if row[field] == filters[field]}
        enrollments = load_enrollments({pk: row['class_id'] for pk, row in rows.items()}, year.q1_start)
        assignments = SubjectAssignment.objects.filter(
            offering_id__in=rows, date__lte=timezone.localdate(), is_active=True, max_grade__gt=0,
        )
        for key in ('quarter', 'category'):
            if key in filters:
                assignments = assignments.filter(**{key: filters[key]})
        scores = defaultdict(dict)
        grades = SubjectGrade.objects.filter(assignment__in=assignments, grade__isnull=False)
        for pk, student, grade in grades.values_list('assignment_id', 'student_id', 'grade').order_by().iterator():
            scores[pk][student] = grade
        totals = defaultdict(float)
        for pk, offering, day, maximum in assignments.values_list('pk', 'offering_id', 'date', 'max_grade'):
            roster = roster_on(enrollments[offering], day)
            row = rows[offering]
            row['possible'] += len(roster)
            marked = roster.intersection(scores[pk])
            row['graded'] += len(marked)
            totals[offering] += 100 * sum(scores[pk][student] for student in marked) / maximum
        for pk, row in rows.items():
            if row['graded']:
                row['mean_score'] = round(totals[pk] / row['graded'], 2)

        def coverage(row):
            return row['graded'] / row['possible'] if row['possible'] else None

        page = report_page(rows.values(), filters, ('subject', 'class_group'), calculated={'coverage': coverage})
        return {**page, 'subjects': subjects, 'classes': classes, 'categories': categories()}


class TeachingWorkload(SchoolReport):
    filter_class = WorkloadFilters

    def report(self, school, year, filters):
        teachers = teacher_rows(school)
        links = teaching_links(year, filters.get('quarter')).filter(teacher_id__in=teachers)
        pairs = {(link.offering_id, link.quarter) for link in links}
        sessions = ScheduleSession.objects.filter(
            schedule__offering_id__in={offering for offering, _ in pairs}, schedule__is_deleted=False,
        ).order_by().values_list('schedule__offering_id', 'schedule__quarter', 'weekday')
        hours = defaultdict(int)
        missing_dates = set()
        today = timezone.localdate()
        for offering, quarter, weekday in sessions:
            pair = offering, quarter
            if pair not in pairs:
                continue
            window = session_window(year, quarter, weekday, today)
            if window is None:
                missing_dates.add(pair)
                continue
            first, last = window
            hours[pair] += max(0, (last - first).days // 7 + 1)

        per_teacher = defaultdict(list)
        for link in links:
            per_teacher[link.teacher_id].append(link)
        for pk, row in teachers.items():
            assigned = per_teacher[pk]
            teacher_pairs = {(link.offering_id, link.quarter) for link in assigned}
            row['hours'] = None if teacher_pairs & missing_dates else sum(hours[p] for p in teacher_pairs)
            row['classes'] = len({link.offering.class_group_id for link in assigned})
            row['offerings'] = len({link.offering_id for link in assigned})
        maximum = max((row['hours'] or 0 for row in teachers.values()), default=0)
        return {**report_page(teachers.values(), filters, ('name',)), 'max_hours': maximum}
