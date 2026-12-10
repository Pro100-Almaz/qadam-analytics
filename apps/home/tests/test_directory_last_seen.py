import pytest
from django.utils import timezone
from django.utils.dateparse import parse_datetime


@pytest.mark.django_db
def test_last_seen_only_in_admin_directories(authenticated_client, admin_user, teacher, student, enrollment):
    seen = timezone.now()
    student.user.last_seen_at = seen
    student.user.save(update_fields=['last_seen_at'])
    year = enrollment.class_group.academic_year_id
    students = f'/api/v1/students/?year={year}'
    teachers = '/api/v1/teachers/'

    client = authenticated_client(admin_user)
    student_row = client.get(students).data['results'][0]
    assert parse_datetime(student_row['last_seen_at']) == seen
    assert client.get(teachers).data['results'][0]['last_seen_at'] is None
    assert client.get(f'/api/v1/students/?year={year + 1}').data['count'] == 0

    client = authenticated_client(teacher.user)
    for url in (students, teachers):
        row = client.get(url).data['results'][0]
        assert 'last_seen_at' not in row
        assert 'last_seen_at' not in row['user']
