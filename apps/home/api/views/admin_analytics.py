from collections import defaultdict
from datetime import datetime

from django.db.models import Exists, OuterRef
from django.utils import timezone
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


class SchoolReport(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        filters = StatisticsFilters(data=request.query_params)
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
    def report(self, school, year, filters):
        teachers = teacher_rows(school)
        links = teaching_links(year, filters.get('quarter')).filter(teacher_id__in=teachers)
        parts = offering_quarter_metrics(links, year, filters.get('category'))
        for teacher in teachers.values():
            teacher.update(empty_metrics())
        for link in links:
            add_metrics(teachers[link.teacher_id], parts[link.offering_id, link.quarter])
        return {'rows': list(teachers.values()), 'categories': categories()}


class StudentAttendance(SchoolReport):
    def report(self, school, year, filters):
        groups = ClassGroup.objects.filter(school_id=school, academic_year=year).select_related('grade_level')
        if year is None:
            return {'rows': [], 'months': []}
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
        rows.sort(key=lambda row: (-row['absent'], row['name'], row['id']))
        return {'rows': rows, 'months': by_month(marks)}


class AssignmentResults(SchoolReport):
    def report(self, school, year, filters):
        if year is None:
            return {'rows': [], 'categories': categories()}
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
        return {'rows': sorted(rows.values(), key=lambda row: (row['subject'], row['class_group'], row['id'])),
                'categories': categories()}


class TeachingWorkload(SchoolReport):
    def report(self, school, year, filters):
        teachers = teacher_rows(school)
        links = teaching_links(year, filters.get('quarter')).filter(teacher_id__in=teachers)
        pairs = {(link.offering_id, link.quarter) for link in links}
        sessions = ScheduleSession.objects.filter(
            schedule__offering_id__in={offering for offering, _ in pairs}, schedule__is_deleted=False,
        ).values_list('schedule__offering_id', 'schedule__quarter', 'weekday', 'time_start', 'time_end')
        hours = defaultdict(float)
        missing_dates = set()
        today = timezone.localdate()
        for offering, quarter, weekday, start, end in sessions:
            pair = offering, quarter
            if pair not in pairs:
                continue
            window = session_window(year, quarter, weekday, today)
            if window is None:
                missing_dates.add(pair)
                continue
            first, last = window
            occurrences = max(0, (last - first).days // 7 + 1)
            duration = datetime.combine(today, end) - datetime.combine(today, start)
            hours[pair] += occurrences * duration.total_seconds() / 3600

        per_teacher = defaultdict(list)
        for link in links:
            per_teacher[link.teacher_id].append(link)
        for pk, row in teachers.items():
            assigned = per_teacher[pk]
            teacher_pairs = {(link.offering_id, link.quarter) for link in assigned}
            row['hours'] = None if teacher_pairs & missing_dates else round(sum(hours[p] for p in teacher_pairs), 2)
            row['classes'] = len({link.offering.class_group_id for link in assigned})
            row['offerings'] = len({link.offering_id for link in assigned})
        return {'rows': sorted(teachers.values(), key=lambda row: (row['hours'] is None, -(row['hours'] or 0)))}
