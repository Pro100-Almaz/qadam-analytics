"""
`can_edit` on the lesson detail and grading responses.

The frontend renders the lesson page and the grading page read-only unless
the response says `can_edit: true`. The flag follows the rule the lesson's
write endpoints enforce, `can_modify_lesson`: an admin role, or a teacher with
a TeachingAssignment on the lesson's offering for exactly the lesson's
quarter, and no teacher at all once the academic year is archived.

Read access is wider than write access: a teacher assigned to a later quarter
of the offering may view an earlier quarter's lesson. That is the case where
the flag matters, so those tests go through the real GET. A teacher with no
assignment on the offering cannot view the lesson at all (403), so for them
the flag is checked on the serializer with a request in context.

The subject grades page (`/subjects/<id>/grades/`) lists lessons from every
class group the subject is offered in, so there the flag is per lesson row.
"""

import pytest
from django.urls import reverse
from rest_framework.test import APIRequestFactory

from apps.lesson.api.serializers import (
    GradingDataSerializer, LessonDetailSerializer,
)
from core.factories import (
    AcademicYearFactory, ClassGroupFactory, LessonFactory, SubjectFactory,
    SubjectOfferingFactory, TeacherFactory, TeachingAssignmentFactory,
)


ENDPOINTS = {
    'detail': ('lesson-api:lesson-detail-delete', LessonDetailSerializer),
    'grading': ('lesson-api:grading', GradingDataSerializer),
}


@pytest.fixture(params=sorted(ENDPOINTS))
def endpoint(request):
    return ENDPOINTS[request.param]


@pytest.fixture
def offering(academic_year):
    return SubjectOfferingFactory(
        class_group=ClassGroupFactory(academic_year=academic_year),
    )


@pytest.fixture
def lesson(offering):
    return LessonFactory(offering=offering, quarter=2)


@pytest.fixture
def assigned_teacher(offering):
    teacher = TeacherFactory()
    TeachingAssignmentFactory(teacher=teacher, offering=offering, quarter=2)
    return teacher


def get_lesson(client, endpoint, lesson):
    url_name, _ = endpoint
    response = client.get(reverse(url_name, args=[lesson.id]))
    assert response.status_code == 200, response.data
    return response.data


def serialized_can_edit(user, endpoint, lesson):
    url_name, serializer_class = endpoint
    request = APIRequestFactory().get(reverse(url_name, args=[lesson.id]))
    request.user = user
    return serializer_class(lesson, context={'request': request}).data['can_edit']


def test_admin_can_edit_lesson(endpoint, lesson, admin_user, authenticated_client):
    data = get_lesson(authenticated_client(admin_user), endpoint, lesson)

    assert data['can_edit'] is True


def test_assigned_teacher_can_edit_lesson(
    endpoint, lesson, assigned_teacher, authenticated_client,
):
    data = get_lesson(authenticated_client(assigned_teacher.user), endpoint, lesson)

    assert data['can_edit'] is True


def test_assigned_teacher_cannot_edit_lesson_in_unassigned_quarter(
    endpoint, offering, assigned_teacher, authenticated_client,
):
    # Assigned to quarter 2, so quarter 1 is readable but not writable.
    earlier = LessonFactory(offering=offering, quarter=1)

    data = get_lesson(authenticated_client(assigned_teacher.user), endpoint, earlier)

    assert data['can_edit'] is False


def test_unassigned_teacher_cannot_edit_lesson(
    endpoint, lesson, authenticated_client,
):
    teacher = TeacherFactory()
    TeachingAssignmentFactory(
        teacher=teacher,
        offering=SubjectOfferingFactory(class_group=lesson.offering.class_group),
        quarter=2,
    )

    assert serialized_can_edit(teacher.user, endpoint, lesson) is False
    url_name, _ = endpoint
    response = authenticated_client(teacher.user).get(
        reverse(url_name, args=[lesson.id]),
    )
    assert response.status_code == 403


def test_teacher_cannot_edit_lesson_in_archived_year(
    endpoint, academic_year, authenticated_client,
):
    archived_year = AcademicYearFactory(is_active=False, archived=True)
    offering = SubjectOfferingFactory(
        class_group=ClassGroupFactory(academic_year=archived_year),
    )
    lesson = LessonFactory(offering=offering, quarter=1)
    teacher = TeacherFactory()
    TeachingAssignmentFactory(teacher=teacher, offering=offering, quarter=1)

    data = get_lesson(authenticated_client(teacher.user), endpoint, lesson)

    assert data['can_edit'] is False


def test_can_edit_key_always_present(
    endpoint, offering, lesson, admin_user, assigned_teacher,
    authenticated_client,
):
    earlier = LessonFactory(offering=offering, quarter=1)
    cases = [
        (admin_user, lesson),
        (assigned_teacher.user, lesson),
        (assigned_teacher.user, earlier),
    ]
    for user, target in cases:
        data = get_lesson(authenticated_client(user), endpoint, target)
        assert isinstance(data['can_edit'], bool)

    _, serializer_class = endpoint
    assert serializer_class(lesson).data['can_edit'] is False


# ── /subjects/<id>/grades/ lesson rows ──

def subject_grades_rows(client, subject, quarter):
    response = client.get(
        reverse('home-api:subject-grades', args=[subject.id]),
        {'quarter': quarter},
    )
    assert response.status_code == 200, response.data
    return {row['id']: row for row in response.data['lessons']}


@pytest.fixture
def subject_world(academic_year):
    """One subject offered in two classes, with a quarter-2 lesson in each."""
    subject = SubjectFactory()
    own = SubjectOfferingFactory(
        subject=subject,
        class_group=ClassGroupFactory(academic_year=academic_year),
    )
    other = SubjectOfferingFactory(
        subject=subject,
        class_group=ClassGroupFactory(academic_year=academic_year),
    )
    teacher = TeacherFactory()
    TeachingAssignmentFactory(teacher=teacher, offering=own, quarter=2)
    return {
        'subject': subject,
        'teacher': teacher,
        'own': own,
        'own_lesson': LessonFactory(offering=own, quarter=2),
        'other_lesson': LessonFactory(offering=other, quarter=2),
    }


def test_admin_can_edit_subject_grades_lessons(
    subject_world, admin_user, authenticated_client,
):
    rows = subject_grades_rows(
        authenticated_client(admin_user), subject_world['subject'], 2,
    )

    assert {row['can_edit'] for row in rows.values()} == {True}
    assert len(rows) == 2


def test_assigned_teacher_can_edit_own_subject_grades_lesson(
    subject_world, authenticated_client,
):
    rows = subject_grades_rows(
        authenticated_client(subject_world['teacher'].user),
        subject_world['subject'], 2,
    )

    assert rows[subject_world['own_lesson'].id]['can_edit'] is True


def test_teacher_cannot_edit_subject_grades_lesson_in_unassigned_quarter(
    subject_world, authenticated_client,
):
    earlier = LessonFactory(offering=subject_world['own'], quarter=1)

    rows = subject_grades_rows(
        authenticated_client(subject_world['teacher'].user),
        subject_world['subject'], 1,
    )

    assert rows[earlier.id]['can_edit'] is False


def test_teacher_does_not_get_subject_grades_lesson_of_unassigned_offering(
    subject_world, authenticated_client,
):
    # Not merely uneditable: a teacher's subject grades list only the
    # offerings they teach (test_subject_grades_teacher_scope.py).
    rows = subject_grades_rows(
        authenticated_client(subject_world['teacher'].user),
        subject_world['subject'], 2,
    )

    assert subject_world['other_lesson'].id not in rows
    assert subject_world['own_lesson'].id in rows


def test_teacher_cannot_edit_subject_grades_lesson_in_archived_year(
    db, authenticated_client,
):
    archived_year = AcademicYearFactory(is_active=True, archived=True)
    subject = SubjectFactory()
    offering = SubjectOfferingFactory(
        subject=subject,
        class_group=ClassGroupFactory(academic_year=archived_year),
    )
    lesson = LessonFactory(offering=offering, quarter=1)
    teacher = TeacherFactory()
    TeachingAssignmentFactory(teacher=teacher, offering=offering, quarter=1)

    rows = subject_grades_rows(authenticated_client(teacher.user), subject, 1)

    assert rows[lesson.id]['can_edit'] is False


def test_subject_grades_can_edit_key_always_present(
    subject_world, admin_user, authenticated_client,
):
    for user in (admin_user, subject_world['teacher'].user):
        rows = subject_grades_rows(
            authenticated_client(user), subject_world['subject'], 2,
        )
        assert rows
        for row in rows.values():
            assert isinstance(row['can_edit'], bool)
