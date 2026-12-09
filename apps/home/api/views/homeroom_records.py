from django.db.models import F, OuterRef, Subquery
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.achievement.models import Achievement, ReadingEntry
from apps.authentication.models import PsychologicalState
from apps.home.models import ClassGroup, Enrollment, HomeroomTeacherAssignment
from apps.home.services_teacher import homeroom_offering_payload, homeroom_offerings
from apps.lesson.api.analytics_common import int_param
from core.permissions import IsTeacherRole


def assigned_groups(user):
    assignments = HomeroomTeacherAssignment.objects.filter(teacher__user=user)
    return ClassGroup.objects.filter(
        pk__in=assignments.values('class_group_id'), academic_year__is_active=True,
    ).select_related('grade_level').order_by('grade_level__number', 'letter', 'pk')


class HomeroomClassList(APIView):
    permission_classes = [IsAuthenticated, IsTeacherRole]

    def get(self, request):
        return Response([
            {'id': group.pk, 'name': group.short_name}
            for group in assigned_groups(request.user)
        ])


class HomeroomOfferings(APIView):
    permission_classes = [IsAuthenticated, IsTeacherRole]

    def get(self, request, pk):
        group = get_object_or_404(assigned_groups(request.user), pk=pk)
        quarter = int_param(request.query_params, 'quarter', 1, 4)
        offerings = homeroom_offerings(group, quarter=quarter)
        return Response([homeroom_offering_payload(offering) for offering in offerings])


class HomeroomRecords(APIView):
    permission_classes = [IsAuthenticated, IsTeacherRole]
    record_types = {
        'wellbeing': (PsychologicalState, 'time_added', ('name', 'score')),
        'achievements': (Achievement, 'created_at', ('category', 'description')),
        'reading': (ReadingEntry, 'created_at', ('title', 'pages_read')),
    }

    def get(self, request, pk):
        group = get_object_or_404(assigned_groups(request.user), pk=pk)
        kind = request.query_params.get('kind')
        if kind not in self.record_types:
            raise ValidationError({'kind': 'Choose wellbeing, achievements, or reading.'})
        model, timestamp, fields = self.record_types[kind]
        latest = model.objects.filter(student_id=OuterRef('student_id')).order_by(
            F(timestamp).desc(nulls_last=True), '-pk',
        )
        roster = list(Enrollment.get_students_in_class(group).annotate(
            latest_id=Subquery(latest.values('pk')[:1]),
        ).order_by('student__user__last_name', 'student__user__first_name', 'student_id'))
        summaries = {
            row['id']: row for row in model.objects.filter(
                pk__in=[entry.latest_id for entry in roster if entry.latest_id],
            ).values('id', *fields)
        }
        return Response([{
            'student_id': entry.student_id,
            'name': entry.student.user.get_full_name().strip() or entry.student.user.username,
            'latest': summaries.get(entry.latest_id),
        } for entry in roster])
