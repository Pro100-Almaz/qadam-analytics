from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.home.models import SubjectGrade
from core.factories import (
    EnrollmentFactory, ScheduleAttendanceFactory, ScheduleSessionFactory, SchoolFactory, SubjectAssignmentFactory,
    SubjectOfferingFactory, SubjectScheduleFactory, TeacherFactory, TeachingAssignmentFactory,
)
from core.tenancy import school_scope


MONDAY = date(2023, 1, 2)
REPORTS = ('teacher-fill', 'assignment-results', 'student-attendance', 'teaching-workload')


@pytest.fixture
def fetch(admin_user, authenticated_client):
    client = authenticated_client(admin_user)

    def report(name, **params):
        response = client.get(reverse(f'home-api:analytics-{name}'), params)
        assert response.status_code == 200, response.data
        return response.data

    return report


def index(report):
    return {r['id']: r for r in report['rows']}


def test_school_fill_matches_each_profile_across_quarters_and_categories(
    teacher, admin_user, authenticated_client, fetch, academic_year,
):
    academic_year.q1_start = academic_year.q1_end = MONDAY
    academic_year.save()
    shared, other = SubjectOfferingFactory.create_batch(2)
    peer, idle = TeacherFactory.create_batch(2)
    for offering, owner, quarter in [(shared, teacher, 1), (other, teacher, 1), (shared, peer, 1), (shared, peer, 2)]:
        TeachingAssignmentFactory(offering=offering, teacher=owner, quarter=quarter)
    for offering in (shared, other):
        student = EnrollmentFactory(class_group=offering.class_group).student
        ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering))
        assignment = SubjectAssignmentFactory(offering=offering, category='exam', date=MONDAY)
        SubjectGrade.objects.create(assignment=assignment, student=student, grade=0)
    SubjectAssignmentFactory(offering=shared, date=MONDAY, quarter=1)
    SubjectAssignmentFactory(offering=shared, date=MONDAY, quarter=2)
    ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=shared, quarter=2))
    for filters in ({}, {'quarter': 1, 'category': 'exam'}, {'quarter': 2}):
        rows = index(fetch('teacher-fill', **filters))
        for owner in (teacher, peer, idle):
            profile = authenticated_client(admin_user).get(
                reverse('home-api:teacher-statistics', args=[owner.user_id]), filters,
            ).data['overall']
            for metric in ('grading', 'attendance'):
                assert rows[owner.user_id][metric] == profile[metric]
    rows = index(fetch('teacher-fill'))
    assert (rows[teacher.user_id]['grading']['completed'], rows[teacher.user_id]['grading']['available']) == (2, 3)
    assert rows[peer.user_id]['attendance']['missing_dates']
    assert not rows[teacher.user_id]['attendance']['missing_dates']
    assert rows[idle.user_id]['grading']['available'] == 0


def test_normalized_scores_with_dated_roster_and_missing_marks(fetch, academic_year):
    offering, empty = SubjectOfferingFactory.create_batch(2)
    students = [e.student for e in EnrollmentFactory.create_batch(2, class_group=offering.class_group)]
    late = EnrollmentFactory(class_group=offering.class_group, start_date=MONDAY + timedelta(days=1)).student
    for maximum, grade, category in [(20, 10, 'exam'), (5, 0, 'lesson')]:
        task = SubjectAssignmentFactory(offering=offering, max_grade=maximum, date=MONDAY, category=category)
        SubjectGrade.objects.create(assignment=task, student=students[0], grade=grade)
        SubjectGrade.objects.create(assignment=task, student=late, grade=maximum)
    for kwargs in ({'max_grade': None}, {'is_active': False}, {'date': timezone.localdate() + timedelta(days=1)}):
        SubjectAssignmentFactory(offering=offering, **({'date': MONDAY} | kwargs))
    rows = index(fetch('assignment-results'))
    assert (rows[offering.pk]['mean_score'], rows[offering.pk]['graded'], rows[offering.pk]['possible']) == (25, 2, 4)
    assert rows[empty.pk]['mean_score'] is None
    assert index(fetch('assignment-results', category='lesson'))[offering.pk]['mean_score'] == 0
    assert index(fetch('assignment-results', quarter=2))[offering.pk]['possible'] == 0


def test_attendance_matches_class_detail_and_monthly_pooled_totals(fetch, authenticated_client, admin_user, academic_year):
    offering, empty = SubjectOfferingFactory.create_batch(2)
    group = offering.class_group
    first, second, _ = [e.student for e in EnrollmentFactory.create_batch(3, class_group=group)]
    for quarter, day in [(1, MONDAY), (2, date(2023, 2, 6))]:
        session = ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering, quarter=quarter))
        ScheduleAttendanceFactory(session=session, date=day, student=first)
        ScheduleAttendanceFactory(session=session, date=day, student=second, status='absent')
        ScheduleAttendanceFactory(session=session, date=day)  # Outside the class roster.
    report = fetch('student-attendance', quarter=1)
    row = index(report)[group.pk]
    detail = authenticated_client(admin_user).get(reverse('lesson-api:analytics-attendance-overview', args=[group.pk]),
                                                 {'quarter': 1}).data
    for key in ('absent', 'recorded', 'attendance_rate'):
        assert row[key] == detail['totals'][key]
    assert (row['recorded'], row['absent'], row['attendance_rate']) == (2, 1, 50)
    assert index(report)[empty.class_group_id]['attendance_rate'] is None
    assert report['months'] == detail['by_month']
    assert len(fetch('student-attendance')['months']) == 2


def test_timetable_hours_follow_quarters_and_shared_sessions(fetch, academic_year, teacher):
    academic_year.q1_start = MONDAY
    academic_year.q1_end = MONDAY + timedelta(days=7)
    academic_year.q2_start = academic_year.q2_end = MONDAY + timedelta(days=14)
    academic_year.save()
    offering = SubjectOfferingFactory()
    peer = TeacherFactory()
    for owner, quarter in ((teacher, 1), (teacher, 2), (peer, 2)):
        TeachingAssignmentFactory(offering=offering, teacher=owner, quarter=quarter)
    for quarter, end in ((1, '09:45'), (2, '10:30')):
        ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering, quarter=quarter), time_end=end)
    rows = index(fetch('teaching-workload'))
    assert (rows[teacher.user_id]['hours'], rows[teacher.user_id]['classes'], rows[teacher.user_id]['offerings']) == (3, 1, 1)
    assert rows[peer.user_id]['hours'] == 1.5
    assert index(fetch('teaching-workload', quarter=1))[peer.user_id]['hours'] == 0
    academic_year.q2_end = None
    academic_year.save()
    assert index(fetch('teaching-workload'))[peer.user_id]['hours'] is None


@pytest.mark.parametrize('report', REPORTS)
def test_school_reports_are_private_and_validate_quarter(report, admin_user, teacher, authenticated_client, fetch):
    with school_scope(SchoolFactory(slug='another')):
        foreign = TeachingAssignmentFactory()
    url = reverse(f'home-api:analytics-{report}')
    assert authenticated_client(teacher.user).get(url).status_code == 403
    assert authenticated_client(admin_user).get(url, {'quarter': 5}).status_code == 400
    foreign_id = {
        'teacher-fill': foreign.teacher.user_id,
        'teaching-workload': foreign.teacher.user_id,
        'assignment-results': foreign.offering_id,
        'student-attendance': foreign.offering.class_group_id,
    }[report]
    assert foreign_id not in index(fetch(report))
