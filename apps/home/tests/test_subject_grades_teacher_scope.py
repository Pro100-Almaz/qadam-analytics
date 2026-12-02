"""
`/subjects/<id>/grades/` narrows to the caller's own classes when the active
role is teacher.

A teacher gets only the offerings they hold a TeachingAssignment on, in any
quarter: a class taught earlier in the year stays visible after someone else
takes it over, and so does one the teacher takes over later. Students,
lessons and every count and average are computed over those offerings alone.
Admins and supervisors keep the whole subject.
"""

import pytest
from django.urls import reverse
from rest_framework import status

from core.factories import (
    ClassGroupFactory, EnrollmentFactory, LessonFactory, StudentFactory,
    SubjectFactory, SubjectOfferingFactory, TeacherFactory,
    TeachingAssignmentFactory, TopicFactory, TopicGradeFactory,
)


@pytest.fixture
def world(academic_year):
    """One subject in classes A and B, a graded Q1 and Q2 lesson in each.

    A topic of weight 100 makes the lesson grade equal the topic grade.
    """
    subject = SubjectFactory()
    offerings, lessons, students = {}, {}, {}
    pupils = {'A': ['a1', 'a2'], 'B': ['b1']}
    for letter, names in pupils.items():
        class_group = ClassGroupFactory(
            academic_year=academic_year, letter=letter,
        )
        offering = SubjectOfferingFactory(
            subject=subject, class_group=class_group,
        )
        enrolled = []
        for name in names:
            student = StudentFactory(academic_year=academic_year)
            EnrollmentFactory(student=student, class_group=class_group)
            students[name] = student
            enrolled.append(student)
        for quarter in (1, 2):
            lesson = LessonFactory(offering=offering, quarter=quarter)
            topic = TopicFactory(lesson=lesson, weight=100)
            for student in enrolled:
                TopicGradeFactory(topic=topic, student=student, grade=70)
            lessons[(letter, quarter)] = lesson
        offerings[letter] = offering
    return subject, offerings, lessons, students


def get_grades(client, subject, **params):
    return client.get(
        reverse('home-api:subject-grades', args=[subject.id]),
        {'quarter': 1, **params},
    )


def lesson_ids(data):
    return {row['id'] for row in data['lessons']}


def ranked_student_ids(data):
    return {row['student_id'] for row in data['top_grades']}


def test_teacher_sees_only_offerings_they_teach(
    world, teacher, authenticated_client,
):
    subject, offerings, lessons, students = world
    TeachingAssignmentFactory(
        teacher=teacher, offering=offerings['A'], quarter=1,
    )

    client = authenticated_client(teacher.user, 'teacher')
    response = get_grades(client, subject)

    assert response.status_code == status.HTTP_200_OK, response.data
    data = response.data
    assert lesson_ids(data) == {lessons[('A', 1)].id}
    assert set(data['lesson_avgs']) == {str(lessons[('A', 1)].id)}
    assert ranked_student_ids(data) == {students['a1'].id, students['a2'].id}
    assert data['students_count'] == 2
    assert data['lessons_count'] == 2


def test_teacher_keeps_offering_taught_in_an_earlier_quarter(
    world, teacher, authenticated_client,
):
    subject, offerings, lessons, students = world
    TeachingAssignmentFactory(
        teacher=teacher, offering=offerings['B'], quarter=1,
    )
    TeachingAssignmentFactory(
        teacher=TeacherFactory(), offering=offerings['B'], quarter=2,
    )

    data = get_grades(
        authenticated_client(teacher.user, 'teacher'), subject, quarter=2,
    ).data

    assert lesson_ids(data) == {lessons[('B', 2)].id}
    assert [row['can_edit'] for row in data['lessons']] == [False]
    assert ranked_student_ids(data) == {students['b1'].id}


def test_teacher_sees_offering_assigned_in_a_later_quarter(
    world, teacher, authenticated_client,
):
    subject, offerings, lessons, _ = world
    TeachingAssignmentFactory(
        teacher=teacher, offering=offerings['A'], quarter=3,
    )

    client = authenticated_client(teacher.user, 'teacher')
    data = get_grades(client, subject).data

    assert lesson_ids(data) == {lessons[('A', 1)].id}


def test_teacher_class_group_filter_on_untaught_class_is_empty(
    world, teacher, authenticated_client,
):
    subject, offerings, _, _ = world
    TeachingAssignmentFactory(
        teacher=teacher, offering=offerings['A'], quarter=1,
    )

    response = get_grades(
        authenticated_client(teacher.user, 'teacher'), subject,
        class_group_id=offerings['B'].class_group_id,
    )

    assert response.status_code == status.HTTP_200_OK, response.data
    assert response.data['students_count'] == 0
    assert response.data['lessons'] == []
    assert response.data['top_grades'] == []


def test_placeholder_assignment_without_quarter_grants_nothing(
    world, teacher, authenticated_client,
):
    subject, offerings, _, _ = world
    TeachingAssignmentFactory(
        teacher=teacher, offering=offerings['A'], quarter=None,
    )

    client = authenticated_client(teacher.user, 'teacher')
    response = get_grades(client, subject)

    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.parametrize('role', ['admin', 'supervisor'])
def test_admin_and_supervisor_still_see_every_class(
    role, world, admin_user, supervisor, authenticated_client,
):
    subject, _, lessons, _ = world
    user = admin_user if role == 'admin' else supervisor.user

    data = get_grades(authenticated_client(user, role), subject).data

    assert lesson_ids(data) == {lessons[('A', 1)].id, lessons[('B', 1)].id}
    assert data['students_count'] == 3
