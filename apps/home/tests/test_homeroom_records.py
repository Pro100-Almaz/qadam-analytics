import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.home.models import HomeroomTeacherAssignment
from core.factories import (
    AcademicYearFactory, ClassGroupFactory, EnrollmentFactory, SubjectOfferingFactory,
    TeacherFactory, TeachingAssignmentFactory,
)


def test_assigned_homerooms(teacher, class_group, authenticated_client):
    client = authenticated_client(teacher.user)
    url = reverse('home-api:homeroom-classes')
    assert client.get(url).data == []
    second = ClassGroupFactory(academic_year=class_group.academic_year)
    past = ClassGroupFactory(academic_year=AcademicYearFactory(is_active=False))
    other = ClassGroupFactory(academic_year=class_group.academic_year)
    for group in [class_group, second, past]:
        HomeroomTeacherAssignment.objects.create(teacher=teacher, class_group=group)
    HomeroomTeacherAssignment.objects.create(teacher=TeacherFactory(), class_group=other)
    assert {group['id'] for group in client.get(url).data} == {class_group.pk, second.pk}
    for group in [past, other]:
        url = reverse('home-api:homeroom-records', args=[group.pk])
        assert client.get(url, {'kind': 'reading'}).status_code == 404


@pytest.mark.parametrize('kind', ['wellbeing', 'achievements', 'reading'])
def test_latest_record_lifecycle(kind, teacher, student, enrollment, authenticated_client):
    group = enrollment.class_group
    HomeroomTeacherAssignment.objects.create(teacher=teacher, class_group=group)
    client = authenticated_client(teacher.user)
    url = reverse('home-api:homeroom-records', args=[group.pk])
    peer = EnrollmentFactory(class_group=group).student

    def latest():
        response = client.get(url, {'kind': kind})
        assert response.status_code == 200
        records = {row['student_id']: row['latest'] for row in response.data}
        assert records[peer.pk] is None
        return records[student.pk]

    assert latest() is None
    create, delete, fields = {
        'reading': ('achievement-api:reading-entry-list-create', 'achievement-api:reading-entry-detail',
                    {'title': 'Book', 'month': 9, 'academic_year': group.academic_year_id}),
        'achievements': ('achievement-api:achievement-list-create', 'achievement-api:achievement-detail',
                         {'category': 'project', 'academic_year': group.academic_year_id}),
        'wellbeing': ('home-api:psychological-state-create', 'home-api:psychological-state-delete',
                      {'state_name': 'Calm', 'score': 4}),
    }[kind]

    def add():
        response = client.post(reverse(create, args=[student.pk]), fields, format='json')
        assert response.status_code == 201, response.data
        return response.data['id']

    first, second = add(), add()
    if kind == 'achievements':
        upload = reverse('achievement-api:attachment-upload', args=['achievement', second])
        certificate = SimpleUploadedFile('certificate.pdf', b'%PDF-1.4', content_type='application/pdf')
        assert client.post(upload, {'files': certificate}, format='multipart').status_code == 201
        history = client.get(reverse(create, args=[student.pk])).data['results']
        assert history[0]['attachments'][0]['original_name'] == 'certificate.pdf'
    assert latest()['id'] == second
    assert client.delete(reverse(delete, args=[second])).status_code == 204
    assert latest()['id'] == first
    assert client.delete(reverse(delete, args=[first])).status_code == 204
    assert latest() is None
    enrollment.status = 'transferred'
    enrollment.save()
    remaining = client.get(url, {'kind': kind}).data
    assert [row['student_id'] for row in remaining] == [peer.pk]
    assert client.get(url, {'kind': 'invalid'}).status_code == 400


def test_grade_offerings_follow_selected_homeroom(teacher, academic_year, authenticated_client):
    client = authenticated_client(teacher.user)
    first, second, other = [ClassGroupFactory(academic_year=academic_year) for _ in range(3)]
    for group in [first, second]:
        HomeroomTeacherAssignment.objects.create(teacher=teacher, class_group=group)
    SubjectOfferingFactory(class_group=first)
    subject = SubjectOfferingFactory(class_group=second)
    subject_teacher = TeacherFactory()
    TeachingAssignmentFactory(offering=subject, teacher=subject_teacher, quarter=2)

    url = reverse('home-api:homeroom-offerings', args=[second.pk])
    response = client.get(url, {'quarter': 2})
    assert response.status_code == 200
    offering, = response.data
    assert offering['id'] == subject.pk
    assert [t['id'] for t in offering['teachers']] == [subject_teacher.pk]
    assert client.get(url, {'quarter': 1}).data[0]['teachers'] == []
    assert client.get(url, {'quarter': 5}).status_code == 400
    assert client.get(reverse('home-api:homeroom-offerings', args=[other.pk])).status_code == 404
