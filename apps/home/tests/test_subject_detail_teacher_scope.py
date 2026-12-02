"""
subjects/<pk>/ narrows to the caller's own classes when the active role is
teacher.

Admins, supervisors and principals keep the whole subject. A teacher gets only
the offerings they hold a TeachingAssignment on, and `students_count` and
`lessons_count` are computed over those offerings alone.
"""

import pytest
from django.urls import reverse

from core.factories import (
    ClassGroupFactory, EnrollmentFactory, LessonFactory, SubjectFactory,
    SubjectOfferingFactory, TeachingAssignmentFactory,
)


@pytest.fixture
def subject_in_two_classes(academic_year):
    """One subject offered to 7A (2 students, 2 Q1 lessons) and 7B (3, 3)."""
    subject = SubjectFactory()
    own = SubjectOfferingFactory(
        subject=subject, class_group=ClassGroupFactory(academic_year=academic_year),
    )
    other = SubjectOfferingFactory(
        subject=subject, class_group=ClassGroupFactory(academic_year=academic_year),
    )
    for offering, size in ((own, 2), (other, 3)):
        for _ in range(size):
            EnrollmentFactory(class_group=offering.class_group)
            LessonFactory(offering=offering, quarter=1)
    return subject, own, other


def detail(client, subject, **params):
    response = client.get(reverse('home-api:subject-detail', args=[subject.pk]), params)
    assert response.status_code == 200, response.data
    return response.data


def offering_ids(data):
    return {row['id'] for row in data['offerings']}


def test_teacher_sees_only_offerings_they_teach(
    subject_in_two_classes, teacher, authenticated_client,
):
    subject, own, _ = subject_in_two_classes
    TeachingAssignmentFactory(teacher=teacher, offering=own, quarter=1)

    data = detail(authenticated_client(teacher.user, 'teacher'), subject, quarter=1)

    assert offering_ids(data) == {own.id}
    assert data['students_count'] == 2
    assert data['lessons_count'] == 2


def test_teacher_quarter_counts_only_classes_taught_that_quarter(
    subject_in_two_classes, teacher, authenticated_client,
):
    subject, own, other = subject_in_two_classes
    TeachingAssignmentFactory(teacher=teacher, offering=own, quarter=1)
    TeachingAssignmentFactory(teacher=teacher, offering=other, quarter=3)
    LessonFactory(offering=other, quarter=3)
    client = authenticated_client(teacher.user, 'teacher')

    first = detail(client, subject, quarter=1)
    third = detail(client, subject, quarter=3)
    whole_year = detail(client, subject)

    assert offering_ids(first) == {own.id}
    assert offering_ids(third) == {other.id}
    assert third['students_count'] == 3
    assert third['lessons_count'] == 1
    assert offering_ids(whole_year) == {own.id, other.id}
    assert whole_year['students_count'] == 5
    assert whole_year['lessons_count'] == 6


def test_teacher_without_assignment_that_quarter_gets_empty_counts(
    subject_in_two_classes, teacher, authenticated_client,
):
    subject, own, _ = subject_in_two_classes
    TeachingAssignmentFactory(teacher=teacher, offering=own, quarter=3)

    data = detail(authenticated_client(teacher.user, 'teacher'), subject, quarter=1)

    assert data['offerings'] == []
    assert data['students_count'] == 0
    assert data['lessons_count'] == 0


@pytest.mark.parametrize('role', ['admin', 'supervisor'])
def test_admin_and_supervisor_see_whole_subject(
    role, subject_in_two_classes, admin_user, supervisor, authenticated_client,
):
    subject, own, other = subject_in_two_classes
    user = admin_user if role == 'admin' else supervisor.user

    data = detail(authenticated_client(user, role), subject, quarter=1)

    assert offering_ids(data) == {own.id, other.id}
    assert data['students_count'] == 5
    assert data['lessons_count'] == 5
