from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.authentication.activity import record_activity
from apps.authentication.models import CustomUser
from core.factories import MinorClassGroupFactory, ParentFactory, SchoolFactory, StudentFactory


pytestmark = pytest.mark.django_db
DIRECTORY = '/api/v1/parents/'


def test_search_class_filter_and_profile(api_client, admin_user, parent, student, enrollment):
    sibling = StudentFactory(user__first_name='Mira', user__last_name='Kim')
    parent.students.add(student, sibling)
    childless = ParentFactory()
    parent.user.phone_number = '+7 701 555 0123'
    parent.user.save(update_fields=['phone_number'])
    api_client.force_authenticate(admin_user)
    for term in ['mira kIM', parent.user.get_full_name(), parent.user.email, '555 0123']:
        result = api_client.get(DIRECTORY, {'search': term, 'class_group': enrollment.class_group_id})
        assert result.status_code == 200
        assert result.data['count'] == 1
        row = result.data['results'][0]
        assert {child['user_id'] for child in row['children']} == {student.user_id, sibling.user_id}
        assert row['last_seen_at'] is None
        assert api_client.get(f'{DIRECTORY}{parent.user_id}/').data == row

    pages = [api_client.get(DIRECTORY, {'page_size': 1, 'page': page}).data for page in (1, 2)]
    assert {p['results'][0]['user_id'] for p in pages} == {parent.user_id, childless.user_id}
    assert api_client.get(DIRECTORY, {'class_group': MinorClassGroupFactory().pk}).status_code == 400


def test_visibility(api_client, admin_user, parent):
    foreign = ParentFactory(user__school=SchoolFactory(slug='directory-school-b'))
    api_client.force_authenticate(admin_user)
    assert api_client.get(f'{DIRECTORY}{foreign.user_id}/').status_code == 404
    assert api_client.get(DIRECTORY).data['count'] == 1
    api_client.force_authenticate(parent.user)
    assert api_client.get(DIRECTORY).status_code == 403
    assert api_client.get(f'{DIRECTORY}{parent.user_id}/').status_code == 403


def test_seen_activity(api_client, parent):
    user = parent.user
    login = reverse('auth-api:login')
    api_client.post(login, {'username': user.username, 'password': 'wrong'})
    user.refresh_from_db()
    assert user.last_seen_at is None
    response = api_client.post(login, {'username': user.username, 'password': 'testpass123'})
    user.refresh_from_db()
    assert user.last_seen_at is not None
    earlier = timezone.now() - timedelta(minutes=6)
    CustomUser.objects.filter(pk=user.pk).update(last_seen_at=earlier)
    api_client.credentials(HTTP_AUTHORIZATION='Bearer ' + response.data['tokens']['access'])
    me = reverse('auth-api:current-user')
    assert api_client.get(me, {'background': '1'}).status_code == 200
    user.refresh_from_db()
    assert user.last_seen_at == earlier
    assert api_client.get(me).status_code == 200
    first_update = CustomUser.objects.get(pk=user.pk).last_seen_at
    record_activity(user)  # A second request started with the stale row.
    user.refresh_from_db()
    new_time = user.last_seen_at
    assert new_time == first_update
    assert new_time > earlier
    assert api_client.get(me).status_code == 200
    user.refresh_from_db()
    assert user.last_seen_at == new_time


def test_deleted_child_is_hidden(api_client, admin_user, parent, student):
    parent.students.add(student)
    student.delete()
    api_client.force_authenticate(admin_user)
    detail = api_client.get(f'{DIRECTORY}{parent.user_id}/')
    assert detail.data['children'] == []
    assert api_client.get(DIRECTORY, {'search': student.user.get_full_name()}).data['count'] == 0
