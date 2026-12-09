from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from apps.home.models import SubjectGrade
from core.tenancy import school_scope
from core.factories import (
    EnrollmentFactory, ScheduleAttendanceFactory, ScheduleSessionFactory, SubjectAssignmentFactory,
    StudentFactory, SubjectOfferingFactory, SubjectScheduleFactory,
    TeacherFactory, TeachingAssignmentFactory, SchoolFactory,
)


def test_teacher_statistics(admin_user, teacher, academic_year, authenticated_client):
    first = date(2023, 1, 2)  # Monday
    academic_year.q1_start = first
    academic_year.q1_end = first + timedelta(weeks=49)
    academic_year.save()
    offering = SubjectOfferingFactory()
    peer = TeacherFactory()
    for person in (teacher, peer):
        TeachingAssignmentFactory(teacher=person, offering=offering, quarter=1)
    session = ScheduleSessionFactory(schedule=SubjectScheduleFactory(offering=offering))
    for week in range(25):
        ScheduleAttendanceFactory(session=session, date=first + timedelta(weeks=week),
                                  marked_by=teacher.user, status='absent')
    ScheduleAttendanceFactory(session=session, date=first, marked_by=teacher.user)
    ScheduleAttendanceFactory(session=session, date=first + timedelta(weeks=25), marked_by=peer.user)
    ScheduleAttendanceFactory(session=session, date=first + timedelta(weeks=26), marked_by=None)

    for index in range(4):
        assignment = SubjectAssignmentFactory(offering=offering, quarter=1, date=first,
                                              category='lesson' if index < 2 else 'exam')
        grade = SubjectGrade(assignment=assignment, student=StudentFactory(), grade=0)
        grade._history_user = teacher.user if index < 2 else peer.user
        grade.save()
        grade._history_user = teacher.user
        grade.comments = 'Feedback'
        grade.save()
        if index == 0:
            enrolled = EnrollmentFactory(class_group=offering.class_group).student
            response = authenticated_client(teacher.user).post(
                reverse('home-api:subject-assignment-grade-list-create', args=[assignment.pk]),
                {'student': enrolled.pk, 'grade': 5}, format='json',
            )
            assert response.status_code == 201, response.data
            assert SubjectGrade.history.get(id=response.data['id']).history_user_id == teacher.user_id
    SubjectAssignmentFactory(offering=offering, quarter=1, date=first, max_grade=None)
    SubjectAssignmentFactory(offering=offering, quarter=1, date=timezone.localdate() + timedelta(days=1))
    SubjectAssignmentFactory(offering=offering, quarter=2, date=first)
    second = SubjectOfferingFactory()
    TeachingAssignmentFactory(teacher=teacher, offering=second, quarter=2)
    SubjectAssignmentFactory(offering=second, quarter=2, date=first)

    url = reverse('home-api:teacher-statistics', args=[teacher.user_id])
    client = authenticated_client(admin_user)
    data = client.get(url).data
    assert data['overall']['grading']['completed'] == 2
    assert data['overall']['grading']['available'] == 5
    data = client.get(url, {'quarter': 1}).data
    assert data['overall']['attendance'] == {
        'available': 50, 'completed': 25, 'missing_dates': False, 'unknown_author': True,
    }
    assert data['overall']['grading']['available'] == 4
    assert data['overall']['grading']['completed'] == 2
    data = client.get(url, {'category': 'exam', 'quarter': 1}).data
    assert data['overall']['grading']['completed'] == 0
    assert data['overall']['grading']['available'] == 2
    assert data['overall']['attendance']['completed'] == 25
    assert client.get(url, {'quarter': 5}).status_code == 400
    assert authenticated_client(peer.user).get(url).status_code == 403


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
    assert result['overall']['grading']['unknown_author']
    assert result['overall']['grading']['completed'] == 0
    result = client.get(url, {'quarter': 3}).data
    assert not result['rows']
    assert result['overall']['grading']['available'] == 0
