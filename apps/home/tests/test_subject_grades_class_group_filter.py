"""
`/subjects/<id>/grades/?class_group_id=N` narrows the whole response to that
class group: the lessons, the students, and every count and average derived
from them. It used to filter only the lesson list, so the students of the
other classes stayed in, scored 0 against lessons that were not theirs, and
dragged `top_grades` and `average_subject_points` down.
"""

import pytest
from django.urls import reverse
from rest_framework import status

from core.factories import (
    ClassGroupFactory, EnrollmentFactory, LessonFactory, StudentFactory,
    SubjectFactory, SubjectOfferingFactory, TopicFactory, TopicGradeFactory,
)


@pytest.fixture
def world(academic_year):
    """One subject in classes A and B, one graded quarter-1 lesson in each.

    A topic of weight 100 makes the lesson grade equal the topic grade.
    """
    subject = SubjectFactory()
    classes, lessons, students = {}, {}, {}
    grades = {'A': {'a1': 80, 'a2': 60}, 'B': {'b1': 90}}
    for letter, pupils in grades.items():
        class_group = ClassGroupFactory(
            academic_year=academic_year, letter=letter,
        )
        offering = SubjectOfferingFactory(
            subject=subject, class_group=class_group,
        )
        lesson = LessonFactory(offering=offering, quarter=1)
        topic = TopicFactory(lesson=lesson, weight=100)
        for name, grade in pupils.items():
            student = StudentFactory(academic_year=academic_year)
            EnrollmentFactory(student=student, class_group=class_group)
            TopicGradeFactory(topic=topic, student=student, grade=grade)
            students[name] = student
        classes[letter] = class_group
        lessons[letter] = lesson
    return subject, classes, lessons, students


def get_grades(client, subject, **params):
    return client.get(
        reverse('home-api:subject-grades', args=[subject.id]),
        {'quarter': 1, **params},
    )


def test_class_group_filter_narrows_students_and_lessons(
    world, admin_user, authenticated_client,
):
    subject, classes, lessons, students = world

    response = get_grades(
        authenticated_client(admin_user), subject,
        class_group_id=classes['A'].id,
    )

    assert response.status_code == status.HTTP_200_OK, response.data
    data = response.data
    assert data['students_count'] == 2
    assert data['lessons_count'] == 1
    assert [row['id'] for row in data['lessons']] == [lessons['A'].id]
    assert set(data['lesson_avgs']) == {str(lessons['A'].id)}
    assert set(data['lesson_avgs'][str(lessons['A'].id)]) == {
        str(students['a1'].id), str(students['a2'].id),
    }


def test_class_group_filter_computes_averages_over_that_class_only(
    world, admin_user, authenticated_client,
):
    subject, classes, _, students = world

    data = get_grades(
        authenticated_client(admin_user), subject,
        class_group_id=classes['A'].id,
    ).data

    ranking = [(row['student_id'], row['grade']) for row in data['top_grades']]
    assert ranking == [(students['a1'].id, 80.0), (students['a2'].id, 60.0)]
    assert data['average_subject_points'] == 70.0
    assert data['completion_percent'] == 100.0


@pytest.mark.parametrize('params', [{}, {'class_group_id': 0}])
def test_no_class_group_filter_covers_every_class(
    params, world, admin_user, authenticated_client,
):
    subject, _, lessons, _ = world

    data = get_grades(authenticated_client(admin_user), subject, **params).data

    assert data['students_count'] == 3
    assert {row['id'] for row in data['lessons']} == {
        lessons['A'].id, lessons['B'].id,
    }


def test_class_group_without_the_subject_gets_empty_response(
    world, academic_year, admin_user, authenticated_client,
):
    subject, _, _, _ = world
    unrelated = ClassGroupFactory(academic_year=academic_year, letter='C')

    data = get_grades(
        authenticated_client(admin_user), subject,
        class_group_id=unrelated.id,
    ).data

    assert data['students_count'] == 0
    assert data['lessons'] == []
    assert data['top_grades'] == []


@pytest.mark.parametrize('params', [
    {'class_group_id': 'abc'},
    {'class_group_id': -1},
    {'quarter': 'x'},
    {'quarter': 5},
])
def test_malformed_query_params_are_a_400(
    params, world, admin_user, authenticated_client,
):
    subject, _, _, _ = world

    response = get_grades(authenticated_client(admin_user), subject, **params)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
