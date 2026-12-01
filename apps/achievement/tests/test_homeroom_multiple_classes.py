"""
A teacher can be homeroom teacher of several classes in the same year.
can_access_student() — and so the achievement POST — must accept a student
of any of those classes, not only the first homeroom assignment found.
"""

import pytest
from django.urls import reverse
from rest_framework import status

from apps.achievement.models import Achievement
from apps.home.models import HomeroomTeacherAssignment
from core.factories import (
    ClassGroupFactory, EnrollmentFactory, StudentFactory, TeacherFactory,
)
from core.permissions import can_access_student


@pytest.fixture
def homeroom_teacher(academic_year):
    teacher = TeacherFactory()
    first = ClassGroupFactory(academic_year=academic_year, letter='A')
    second = ClassGroupFactory(academic_year=academic_year, letter='B')
    for class_group in (first, second):
        HomeroomTeacherAssignment.objects.create(
            teacher=teacher, class_group=class_group,
        )
    return teacher, first, second


def _student_in(class_group, academic_year):
    student = StudentFactory(academic_year=academic_year)
    EnrollmentFactory(student=student, class_group=class_group)
    return student


def test_homeroom_teacher_can_access_students_of_every_homeroom_class(
    homeroom_teacher, academic_year,
):
    teacher, first, second = homeroom_teacher

    assert can_access_student(teacher.user, _student_in(first, academic_year))
    assert can_access_student(teacher.user, _student_in(second, academic_year))


def test_homeroom_teacher_cannot_access_student_of_another_class(
    homeroom_teacher, academic_year,
):
    teacher, _, _ = homeroom_teacher
    other = ClassGroupFactory(academic_year=academic_year, letter='C')

    student = _student_in(other, academic_year)

    assert not can_access_student(teacher.user, student)


@pytest.mark.parametrize('which', ['first', 'second'])
def test_homeroom_teacher_creates_achievement_in_either_homeroom_class(
    which, homeroom_teacher, academic_year, authenticated_client,
):
    teacher, first, second = homeroom_teacher
    student = _student_in(first if which == 'first' else second, academic_year)

    response = authenticated_client(teacher.user).post(
        reverse('achievement-api:achievement-list-create', args=[student.pk]),
        {'academic_year': academic_year.pk, 'category': 'olympiad'},
        format='json',
    )

    assert response.status_code == status.HTTP_201_CREATED, response.data
    assert Achievement.objects.filter(student=student).exists()
