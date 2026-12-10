from django.db.models import Prefetch, Q, Value
from django.db.models.functions import Concat
from rest_framework import serializers
from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.permissions import IsAuthenticated

from apps.authentication.models import Parent, Student
from apps.home.models import ClassGroup, Enrollment
from core.pagination import StudentListPagination
from core.permissions import IsAdminRole


class DirectoryPersonSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(read_only=True)
    full_name = serializers.CharField(source='user.get_full_name', read_only=True)


class ParentSerializer(DirectoryPersonSerializer):
    phone_number = serializers.CharField(source='user.phone_number', read_only=True)
    email = serializers.EmailField(source='user.email', read_only=True)
    last_seen_at = serializers.DateTimeField(source='user.last_seen_at', read_only=True)
    children = DirectoryPersonSerializer(source='directory_children', many=True, read_only=True)


class ParentDirectoryQuery:
    serializer_class = ParentSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]

    def visible_children(self):
        return Student.objects.filter(user__school_id=self.request.user.school_id,
                                      user__is_deleted=False).select_related('user')

    def get_queryset(self):
        return Parent.objects.filter(
            user__school_id=self.request.user.school_id, user__is_deleted=False,
        ).select_related('user').prefetch_related(Prefetch(
            'students', queryset=self.visible_children().order_by('user__last_name', 'user__first_name', 'pk'),
            to_attr='directory_children',
        )).order_by('user__last_name', 'user__first_name', 'user_id')


class ParentDirectory(ParentDirectoryQuery, ListAPIView):
    pagination_class = StudentListPagination

    def get_queryset(self):
        parents = super().get_queryset()
        group_id = self.request.query_params.get('class_group')
        if group_id is not None:
            field = serializers.PrimaryKeyRelatedField(queryset=ClassGroup.objects.filter(
                school_id=self.request.user.school_id, category='major',
            ), pk_field=serializers.IntegerField(min_value=1, max_value=2**63-1))
            group = field.run_validation(group_id)
            members = Enrollment.objects.filter(class_group=group, status='active').values('student_id')
            parents = parents.filter(students__in=self.visible_children().filter(pk__in=members))

        search = self.request.query_params.get('search', '').strip()
        if search:
            name = Concat('user__first_name', Value(' '), 'user__last_name')
            children = self.visible_children().annotate(child_name=name).filter(child_name__icontains=search)
            parents = parents.annotate(parent_name=name).filter(
                Q(parent_name__icontains=search) | Q(user__phone_number__icontains=search)
                | Q(user__email__icontains=search) | Q(students__in=children)
            )
        return parents.distinct()


class ParentProfile(ParentDirectoryQuery, RetrieveAPIView):
    lookup_field = 'user_id'
