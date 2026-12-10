from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.home.models import AssignmentCategory, HomeroomTeacherAssignment, SubjectGrade
from core.tenancy import school_scope
from core.factories import (
    EnrollmentFactory, ScheduleAttendanceFactory, ScheduleSessionFactory, SubjectAssignmentFactory,
    MinorClassGroupFactory, StudentFactory, SubjectOfferingFactory, SubjectScheduleFactory,
    TeacherFactory, TeachingAssignmentFactory, SchoolFactory,
)


MONDAY = date(2023, 1, 2)


@pytest.fixture
def offering(academic_year, teacher):
    academic_year.q1_start = MONDAY
    academic_year.q1_end = MONDAY
    academic_year.save()
    offering = SubjectOfferingFactory()
    TeachingAssignmentFactory(teacher=teacher, offering=offering, quarter=1)
    return offering


@pytest.fixture
def statistics(admin_user, authenticated_client):
    def fetch(teacher, **params):
        response = authenticated_client(admin_user).get(reverse('home-api:teacher-statistics', args=[teacher.user_id]), params)
        assert response.status_code == 200
        return response.data

    return fetch


def test_attendance_requires_every_student_and_is_shared(offering, teacher, admin_user, statistics):
    students = [entry.student for entry in EnrollmentFactory.create_batch(20, class_group=offering.class_group)]
    peer = TeacherFactory()
    TeachingAssignmentFactory(offering=offering, teacher=peer, quarter=1)
    homeroom = TeacherFactory()
    HomeroomTeacherAssignment.objects.create(class_group=offering.class_group, teacher=homeroom)
    session = ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering))
    ScheduleSessionFactory(schedule=session.schedule, time_start='13:00', time_end='14:00')
    for student in students[:-1]:
        ScheduleAttendanceFactory(session=session, date=MONDAY, student=student, marked_by=homeroom.user)
    # An entry for a student outside the class cannot stand in for the missing mark.
    ScheduleAttendanceFactory(session=session, date=MONDAY, marked_by=admin_user)
    partial = statistics(teacher)['overall']['attendance']
    assert (partial['completed'], partial['available']) == (0, 2)

    final_mark = ScheduleAttendanceFactory(session=session, date=MONDAY, student=students[-1],
                                          status='absent', marked_by=None)
    metric = statistics(teacher)['overall']['attendance']
    assert metric == {'available': 2, 'completed': 1, 'unknown_author': False, 'missing_dates': False}
    assert statistics(peer)['overall']['attendance'] == metric
    assert statistics(homeroom)['rows'] == []
    final_mark.delete()
    assert statistics(teacher)['overall']['attendance']['completed'] == 0


@pytest.mark.parametrize('code, size, needed', [('lesson', 20, 6), ('lesson', 21, 7), ('exam', 20, 20)])
def test_grading_uses_category_threshold(offering, teacher, statistics, code, size, needed):
    category = AssignmentCategory.builtin(code)
    students = [entry.student for entry in EnrollmentFactory.create_batch(size, class_group=offering.class_group)]
    assignment = SubjectAssignmentFactory(offering=offering, category=category, date=MONDAY)
    peer = TeacherFactory()
    TeachingAssignmentFactory(offering=offering, teacher=peer, quarter=1)
    for student in students[:needed - 1]:
        SubjectGrade.objects.create(assignment=assignment, student=student, grade=4)
    SubjectGrade.objects.create(assignment=assignment, student=StudentFactory(), grade=4)
    grade = SubjectGrade.objects.create(assignment=assignment, student=students[needed - 1], comments='Feedback')
    metric = statistics(teacher)['overall']['grading']
    assert (metric['completed'], metric['available']) == (0, 1)
    grade.grade = 0
    grade._history_user = peer.user
    grade.save()
    metric = statistics(teacher)['overall']['grading']
    assert (metric['completed'], metric['available'], metric['unknown_author']) == (1, 1, False)
    assert statistics(peer)['overall']['grading'] == metric
    if code == 'lesson':
        category.fulfillment_threshold_percent = 100
        category.save()
        assert statistics(teacher)['overall']['grading']['completed'] == 0
    grade.delete()
    assert statistics(teacher)['overall']['grading']['completed'] == 0


def test_historical_subgroup_roster(academic_year, teacher, statistics):
    following_monday = MONDAY + timedelta(weeks=1)
    academic_year.q1_start = MONDAY
    academic_year.q1_end = following_monday
    academic_year.save()
    subgroup = MinorClassGroupFactory(academic_year=academic_year)
    offering = SubjectOfferingFactory(class_group=subgroup)
    TeachingAssignmentFactory(teacher=teacher, offering=offering, quarter=1)
    former = EnrollmentFactory(class_group=subgroup, status='transferred', end_date=following_monday).student
    newcomer = EnrollmentFactory(class_group=subgroup, start_date=following_monday).student
    EnrollmentFactory(class_group=subgroup, status='withdrawn', end_date=None)
    EnrollmentFactory(student=newcomer)  # The student's major class has its own roster.
    session = ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering, class_group=subgroup))
    for day in [MONDAY, following_monday]:
        ScheduleAttendanceFactory(session=session, date=day, student=former)
        assignment = SubjectAssignmentFactory(offering=offering, category='exam', date=day)
        SubjectGrade.objects.create(assignment=assignment, student=former, grade=0)
    for metric in statistics(teacher)['overall'].values():
        assert (metric['completed'], metric['available']) == (1, 2)
    ScheduleAttendanceFactory(session=session, date=following_monday, student=newcomer)
    SubjectGrade.objects.create(assignment=assignment, student=newcomer, grade=0)
    for metric in statistics(teacher)['overall'].values():
        assert (metric['completed'], metric['available']) == (2, 2)


def test_report_filters_and_empty_roster(offering, teacher, authenticated_client, statistics):
    ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering))
    SubjectAssignmentFactory(offering=offering, date=MONDAY, category='exam')
    for metric in statistics(teacher)['overall'].values():
        assert (metric['completed'], metric['available']) == (0, 0)
    EnrollmentFactory(class_group=offering.class_group)
    SubjectAssignmentFactory(offering=offering, date=MONDAY, max_grade=None)
    SubjectAssignmentFactory(offering=offering, date=MONDAY, is_active=False)
    SubjectAssignmentFactory(offering=offering, date=timezone.localdate() + timedelta(days=1))
    SubjectAssignmentFactory(offering=offering, date=MONDAY, quarter=2)
    assert statistics(teacher, quarter=1)['overall']['grading']['available'] == 1
    metrics = statistics(teacher, category='lesson')['overall']
    assert metrics['attendance']['available'] == 1
    assert metrics['grading']['available'] == 0
    assert statistics(teacher, quarter=2)['rows'] == []
    url = reverse('home-api:teacher-statistics', args=[teacher.user_id])
    assert authenticated_client(teacher.user).get(url).status_code == 403


def test_grade_saved_via_api_counts_for_co_teacher(offering, teacher, authenticated_client, statistics):
    student = EnrollmentFactory(class_group=offering.class_group).student
    peer = TeacherFactory()
    TeachingAssignmentFactory(teacher=peer, offering=offering, quarter=1)
    assignment = SubjectAssignmentFactory(offering=offering, date=MONDAY)
    response = authenticated_client(peer.user).post(
        reverse('home-api:subject-assignment-grade-list-create', args=[assignment.pk]),
        {'student': student.pk, 'grade': 5}, format='json',
    )
    assert response.status_code == 201, response.data
    assert SubjectGrade.history.get(id=response.data['id']).history_user_id == peer.user_id
    assert statistics(teacher)['overall']['grading']['completed'] == 1


def test_statistics_private_to_school(admin_user, authenticated_client):
    with school_scope(SchoolFactory(slug="other")):
        other = TeacherFactory()
    url = reverse('home-api:teacher-statistics', args=[other.user_id])
    assert authenticated_client(admin_user).get(url).status_code == 404


def test_statistics_incomplete_calendar_and_empty_quarter(admin_user, teacher, authenticated_client):
    offering = SubjectOfferingFactory()
    TeachingAssignmentFactory(teacher=teacher, offering=offering, quarter=2)
    ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering, quarter=2))
    assignment = SubjectAssignmentFactory(offering=offering, quarter=2, date=timezone.localdate())
    SubjectGrade.objects.create(assignment=assignment, student=StudentFactory(), grade=1)
    client = authenticated_client(admin_user)
    url = reverse('home-api:teacher-statistics', args=[teacher.user_id])
    result = client.get(url, {'quarter': 2}).data
    assert result['overall']['attendance']['missing_dates']
    assert not result['overall']['grading']['unknown_author']
    assert client.get(url, {'quarter': 5}).status_code == 400
    assert result['overall']['grading']['completed'] == 0
    result = client.get(url, {'quarter': 3}).data
    assert not result['rows']
    assert result['overall']['grading']['available'] == 0
