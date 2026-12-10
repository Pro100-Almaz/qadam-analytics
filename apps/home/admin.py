# -*- encoding: utf-8 -*-
"""
Copyright (c) 2019 - present AppSeed.us
"""

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Count, Q
from django.utils.html import format_html
from modeltranslation.admin import TranslationAdmin
from apps.home.admin_forms import ClassGroupMultipleChoiceField, class_group_formfield
from apps.home.models import (
    Subject, AcademicYear, GradeLevel, ClassGroup, ClassGroupCollection,
    MinorClassGroup, Enrollment, SubjectOffering, TeachingAssignment,
    HomeroomTeacherAssignment, AssignmentCategory,
)

from apps.lesson.models import Lesson
from apps.authentication.models import Teacher
from core.admin_mixins import SchoolScopedAdminMixin, SoftDeleteAdminMixin


def _unscoped_admin_formfield(field, **kwargs):
    """Build ModelForm FK fields without querying a tenant at import time."""
    if isinstance(field, models.ForeignKey):
        return forms.ModelChoiceField(
            queryset=field.remote_field.model._base_manager.none(),
            required=not field.blank,
            label=field.verbose_name.capitalize(),
            help_text=field.help_text,
            to_field_name=field.remote_field.field_name,
        )
    return field.formfield(**kwargs)


admin.site.register(GradeLevel)


@admin.register(AssignmentCategory)
class AssignmentCategoryAdmin(TranslationAdmin):
    """
    Kinds of SubjectAssignment (spec 0005). Shared by every school: a category
    added here shows up for all of them.

    A category still used by an assignment cannot be deleted (PROTECT, and
    Django's delete page says which rows hold it). System categories — those
    with a detail model, i.e. `homework` — can never be deleted, and no
    category's code changes once created, because clients filter by it.

    The name is entered in every language in settings.LANGUAGES (spec 0006):
    TranslationAdmin shows one field per language, and translation.py makes
    all of them required.
    """
    list_display = ("name_en", "name_ru", "name_kk", "code", "fulfillment_threshold_percent", "assignment_count", "is_system")
    search_fields = ("name_en", "name_ru", "name_kk", "code")
    ordering = ("name_en",)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_assignment_count=Count(
            "assignments", filter=Q(assignments__is_deleted=False),
        ))

    @admin.display(description="Assignments", ordering="_assignment_count")
    def assignment_count(self, obj):
        return obj._assignment_count

    @admin.display(description="System", boolean=True)
    def is_system(self, obj):
        return obj.is_system

    def get_readonly_fields(self, request, obj=None):
        return ("code",) if obj is not None else ()

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_system:
            return False
        return super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        system = queryset.filter(code__in=AssignmentCategory.SYSTEM_CODES)
        if system.exists():
            self.message_user(
                request,
                "System categories cannot be deleted: "
                + ", ".join(system.values_list("code", flat=True)),
                messages.ERROR,
            )
            queryset = queryset.exclude(code__in=AssignmentCategory.SYSTEM_CODES)
        super().delete_queryset(request, queryset)


class ClassGroupCategoryMixin:
    """For admins with a `class_group` FK: offer and label both categories."""

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "class_group":
            return class_group_formfield(db_field, **kwargs)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def class_group_category(self, obj):
        return obj.class_group.get_category_display() if obj.class_group else "—"
    class_group_category.short_description = "Тип класса"
    class_group_category.admin_order_field = "class_group__category"


@admin.register(Subject)
class SubjectAdmin(SoftDeleteAdminMixin, SchoolScopedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "language_group", "status")
    list_filter = ("status", "language_group")
    search_fields = ("name",)


class TeachingAssignmentInlineForm(forms.ModelForm):
    """Only the quarter is editable; a new row is a copy of an existing one.

    `teacher` and `role` are not form fields, so a POST cannot set them: a new
    row takes both from the `copy_from` row of the same offering.
    """

    copy_from = forms.IntegerField(widget=forms.HiddenInput, required=False)

    class Meta:
        model = TeachingAssignment
        fields = ('quarter',)
        widgets = {'quarter': forms.NumberInput(attrs={'min': 1, 'max': 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk is None:
            self.fields['quarter'].required = True

    def clean(self):
        cleaned_data = super().clean()
        if self.instance.pk is None:
            source = TeachingAssignment.objects.filter(
                pk=cleaned_data.get('copy_from'),
                offering_id=self.instance.offering_id,
            ).first()
            if source is None:
                raise ValidationError(
                    "Use the copy icon on an existing row to add an assignment."
                )
            self.instance.teacher_id = source.teacher_id
            self.instance.role = source.role
        return cleaned_data


class TeachingAssignmentInlineFormSet(forms.BaseInlineFormSet):
    """Check the live (offering, quarter, teacher) rule before saving.

    ModelForm skips that constraint because `teacher` is not a form field, so
    a duplicate would otherwise surface as an IntegrityError.
    """

    def clean(self):
        super().clean()
        taken = set()
        if self.instance.pk is not None:  # unsaved on the offering add page
            in_formset = {f.instance.pk for f in self.forms if f.instance.pk}
            taken = set(
                TeachingAssignment.objects.filter(
                    offering=self.instance, quarter__isnull=False,
                ).exclude(pk__in=in_formset).values_list('teacher_id', 'quarter')
            )
        for form in self.forms:
            if not hasattr(form, 'cleaned_data') or self._should_delete_form(form):
                continue
            if form.instance.pk is None and not form.has_changed():
                continue
            quarter = form.cleaned_data.get('quarter')
            if quarter is None or form.instance.teacher_id is None:
                continue
            key = (form.instance.teacher_id, quarter)
            if key in taken:
                form.add_error(
                    'quarter',
                    f"{form.instance.teacher} already has quarter {quarter}.",
                )
            taken.add(key)


class TeachingAssignmentInline(admin.TabularInline):
    model = TeachingAssignment
    form = TeachingAssignmentInlineForm
    formset = TeachingAssignmentInlineFormSet
    extra = 0
    # `copy_from` is hidden; the admin renders only hidden fields it is told about.
    fields = ("teacher", "role", "quarter", "copy", "copy_from")
    readonly_fields = ("teacher", "role", "copy")

    class Media:
        js = ("js/admin/teaching_assignment_copy.js",)
        css = {"all": ("css/admin/teaching_assignment_copy.css",)}

    @admin.display(description="Copy")
    def copy(self, obj):
        if obj is None or obj.pk is None:
            return ""
        return format_html(
            '<button type="button" class="ta-copy" data-id="{}" data-teacher="{}" '
            'data-role="{}" title="Copy to another quarter">&#x2398;</button>',
            obj.pk, obj.teacher, obj.get_role_display(),
        )


class LessonInline(admin.TabularInline):
    model = Lesson
    extra = 0
    fields = ("title", "date", "quarter", "order")


@admin.register(SubjectOffering)
class SubjectOfferingAdmin(SoftDeleteAdminMixin, SchoolScopedAdminMixin, ClassGroupCategoryMixin, admin.ModelAdmin):
    list_display = (
        "__str__", "subject", "class_group", "class_group_category",
        "academic_year", "get_primary_teacher",
    )
    list_filter = (
        "class_group__academic_year", "class_group__category", "subject",
        "class_group__grade_level",
    )
    search_fields = (
        "subject__name",
        "class_group__letter",
        "class_group__grade_level__number",
        "class_group__academic_year__year",
    )
    ordering = ("-class_group__academic_year__year", "class_group", "subject")
    inlines = [TeachingAssignmentInline, LessonInline]

    fieldsets = (
        (None, {
            "fields": ("subject", "class_group")
        }),
        ("Grading Configuration", {
            "fields": ("max_points", "grading_strategy"),
            "classes": ("collapse",)
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            "subject", "class_group", "class_group__grade_level",
            "class_group__academic_year",
        )

    def get_primary_teacher(self, obj):
        teacher = obj.get_primary_teacher()
        return str(teacher) if teacher else "-"
    get_primary_teacher.short_description = "Primary Teacher"


@admin.register(TeachingAssignment)
class TeachingAssignmentAdmin(SoftDeleteAdminMixin, admin.ModelAdmin):
    class Form(forms.ModelForm):
        class Meta:
            model = TeachingAssignment
            fields = '__all__'
            formfield_callback = _unscoped_admin_formfield

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.fields['teacher'].queryset = Teacher.objects.select_related('user')

    form = Form
    list_display = ("teacher", "offering", "role", "quarter")
    list_filter = ("role", "quarter", "offering__class_group__academic_year")
    search_fields = ("teacher__user__first_name", "teacher__user__last_name")
    autocomplete_fields = ("teacher", "offering")
    ordering = ("-offering__class_group__academic_year__year", "offering", "teacher")

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ()
        return ('offering',)

    def save_model(self, request, obj, form, change):
        obj._history_user = request.user
        super().save_model(request, obj, form, change)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            "teacher__user", "offering__subject", "offering__class_group",
            "offering__class_group__grade_level", "offering__class_group__academic_year",
        )


@admin.register(HomeroomTeacherAssignment)
class HomeroomTeacherAssignmentAdmin(SoftDeleteAdminMixin, admin.ModelAdmin):
    list_display = ("teacher", "class_group", "academic_year")
    list_filter = ("class_group__academic_year", "class_group__grade_level")
    search_fields = (
        "teacher__user__first_name",
        "teacher__user__last_name",
        "teacher__user__username",
        "class_group__letter",
    )
    ordering = ("-class_group__academic_year__year", "class_group", "teacher")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "teacher":
            kwargs["queryset"] = Teacher.objects.select_related("user").all()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        homeroom_group, _ = Group.objects.get_or_create(name="HomeroomTeacher")
        obj.teacher.user.groups.add(homeroom_group)

    @staticmethod
    def _remove_role_if_unassigned(teacher_ids):
        homeroom_group = Group.objects.filter(name="HomeroomTeacher").first()
        if not homeroom_group:
            return

        teachers = Teacher.objects.filter(pk__in=teacher_ids).select_related("user")
        for teacher in teachers:
            if not teacher.homeroom_assignments.exists():
                teacher.user.groups.remove(homeroom_group)

    def delete_model(self, request, obj):
        teacher_id = obj.teacher_id
        super().delete_model(request, obj)
        self._remove_role_if_unassigned([teacher_id])

    def delete_queryset(self, request, queryset):
        teacher_ids = list(queryset.values_list("teacher_id", flat=True).distinct())
        super().delete_queryset(request, queryset)
        self._remove_role_if_unassigned(teacher_ids)


@admin.register(Lesson)
class LessonAdmin(SoftDeleteAdminMixin, admin.ModelAdmin):
    list_display = ("title", "offering", "date", "quarter")
    list_filter = ("quarter", "offering__class_group__academic_year", "offering__subject")
    search_fields = ("title", "description")
    ordering = ("offering", "date", "order")
    date_hierarchy = "date"


@admin.register(AcademicYear)
class AcademicYearAdmin(SoftDeleteAdminMixin, admin.ModelAdmin):
    list_display = ("year", "is_active", "archived")
    search_fields = ("year",)
    ordering = ("-year",)
    list_filter = ("is_active", "archived")


class ClassGroupEnrollmentFormSet(forms.BaseInlineFormSet):
    """Turns enrollment save errors into form errors instead of a 500.

    Django cannot do it for us here: the inline's FK is excluded from model
    validation, so `validate_constraints()` skips any constraint naming
    `class_group` (`unique_active_enrollment_per_class_group`), and
    `Enrollment.save()` runs `validate_single_major` only after validation.
    """

    def clean(self):
        super().clean()
        seen = set()
        active_forms = []
        for form in self.forms:
            if not form.cleaned_data or self._should_delete_form(form):
                continue
            student = form.cleaned_data.get('student')
            if student is None or form.cleaned_data.get('status') != 'active':
                continue
            if student.pk in seen:
                form.add_error('student', 'Этот ученик уже указан выше как активный.')
                continue
            seen.add(student.pk)
            active_forms.append(form)

        if not active_forms or self.instance.pk is None:
            return
        # Rows in this formset are judged by their submitted values, not their
        # stored ones — one may be leaving 'active' or being deleted right now.
        in_formset = {form.instance.pk for form in self.initial_forms}
        taken = set(
            Enrollment.objects.filter(
                class_group=self.instance, status='active', student_id__in=seen,
            ).exclude(pk__in=in_formset).values_list('student_id', flat=True)
        )
        for form in active_forms:
            if form.cleaned_data['student'].pk in taken:
                form.add_error('student', 'Ученик уже активно зачислен в эту группу.')
                continue
            try:
                form.instance.validate_single_major()
            except ValidationError as exc:
                form.add_error('student', exc.messages)


class ClassGroupEnrollmentInline(admin.TabularInline):
    """Enroll students straight from the class / subgroup page."""
    model = Enrollment
    formset = ClassGroupEnrollmentFormSet
    extra = 0
    fields = ("student", "status", "start_date", "end_date")
    raw_id_fields = ("student",)
    verbose_name = "Зачисление"
    verbose_name_plural = "Зачисления"

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("student__user")


class BaseClassGroupAdmin(SoftDeleteAdminMixin, SchoolScopedAdminMixin, admin.ModelAdmin):
    """CRUD shared by classes and Подгруппы; subclasses pin one category."""
    category = None

    list_display = ("__str__", "grade_level", "letter", "academic_year", "students_count", "offerings_count")
    list_filter = ("academic_year", "grade_level")
    search_fields = ("letter", "grade_level__number", "academic_year__year")
    ordering = ("academic_year", "grade_level", "letter")
    exclude = ("category",)
    inlines = [ClassGroupEnrollmentInline]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(
            category=self.category
        ).select_related("grade_level", "academic_year").annotate(
            _students_count=Count(
                "enrollments",
                filter=Q(enrollments__status="active", enrollments__is_deleted=False),
                distinct=True,
            ),
            _offerings_count=Count(
                "subject_offerings",
                filter=Q(subject_offerings__is_deleted=False),
                distinct=True,
            ),
        )

    def save_model(self, request, obj, form, change):
        obj.category = self.category
        super().save_model(request, obj, form, change)

    def students_count(self, obj):
        return obj._students_count
    students_count.short_description = "Учеников"
    students_count.admin_order_field = "_students_count"

    def offerings_count(self, obj):
        return obj._offerings_count
    offerings_count.short_description = "Предметов"
    offerings_count.admin_order_field = "_offerings_count"


class MajorClassGroupForm(forms.ModelForm):
    """The class form plus its constellation of подгруппы.

    `minor_groups` is deliberately left out of the admin's fieldsets: the
    change_form template renders it below the enrollment inline instead.
    """
    minor_groups = ClassGroupMultipleChoiceField(
        # None, not `.objects.none()`: a class body runs at import, where
        # there is no request and so no school scope. `__init__` below
        # sets the real queryset per form instance, inside the scope.
        queryset=None,
        required=False,
        label="Подгруппы",
        widget=FilteredSelectMultiple("подгруппы", is_stacked=False),
        help_text=(
            "Подгруппы, привязанные к этому классу. Одна подгруппа может быть "
            "привязана к нескольким классам."
        ),
    )

    academic_year = forms.ModelChoiceField(
        # Declared, not left to Meta.fields: ModelFormMetaclass resolves an
        # auto-generated FK field's queryset at *class definition*, which is
        # before any request exists. Declaring it makes fields_for_model skip
        # the field entirely; __init__ below supplies the real queryset.
        queryset=None,
        required=False,
        label="Учебный год",
    )

    class Meta:
        model = ClassGroup
        fields = ("grade_level", "letter", "academic_year")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["academic_year"].queryset = AcademicYear.objects.order_by("-year")
        available = MinorClassGroup.objects.select_related("grade_level", "academic_year")
        if self.instance.academic_year_id:
            available = available.filter(academic_year_id=self.instance.academic_year_id)
        self.fields["minor_groups"].queryset = available.order_by("grade_level__number", "letter")
        self.fields["minor_groups"].initial = ClassGroupCollection.get_minor_groups(self.instance)

    def clean(self):
        cleaned_data = super().clean()
        academic_year = cleaned_data.get("academic_year")
        minor_groups = cleaned_data.get("minor_groups")
        if academic_year and minor_groups:
            other_year = [
                group.short_name for group in minor_groups
                if group.academic_year_id != academic_year.pk
            ]
            if other_year:
                self.add_error("minor_groups", ValidationError(
                    "Подгруппы из другого учебного года: %(groups)s.",
                    params={"groups": ", ".join(other_year)},
                ))
        return cleaned_data


@admin.register(ClassGroup)
class ClassGroupAdmin(BaseClassGroupAdmin):
    """Regular (major) classes — a student belongs to exactly one of them."""
    category = ClassGroup.MAJOR_CHOICE

    form = MajorClassGroupForm
    change_form_template = "admin/home/classgroup/change_form.html"
    fields = ("grade_level", "letter", "academic_year")
    list_display = (
        "__str__", "grade_level", "letter", "academic_year",
        "students_count", "offerings_count", "minor_groups_list",
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("collection__minor_groups")

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        # Binds the constellation, creating or deleting it as the selection needs.
        ClassGroupCollection.bind_minor_groups(
            form.instance, form.cleaned_data.get("minor_groups")
        )

    def minor_groups_list(self, obj):
        groups = ClassGroupCollection.get_minor_groups(obj)
        return ", ".join(group.short_name for group in groups) if groups else "—"
    minor_groups_list.short_description = "Подгруппы"


@admin.register(MinorClassGroup)
class MinorClassGroupAdmin(BaseClassGroupAdmin):
    """Подгруппы — minor groups a student joins alongside their class."""
    category = ClassGroup.MINOR_CHOICE

    list_display = (
        "__str__", "letter", "grade_level", "academic_year",
        "students_count", "offerings_count", "bound_classes",
    )
    ordering = ("academic_year", "letter")

    fields = ("letter", "grade_level", "academic_year")

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("collections__major")

    def bound_classes(self, obj):
        classes = [collection.major for collection in obj.collections.all()]
        return ", ".join(c.short_name for c in classes) if classes else "—"
    bound_classes.short_description = "Классы"

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        letter = form.base_fields.get("letter")
        if letter:
            letter.label = "Название"
            letter.help_text = "Название подгруппы, например «English Advanced» или «Шахматы»."
        grade_level = form.base_fields.get("grade_level")
        if grade_level:
            grade_level.help_text = "Необязательно — оставьте пустым для подгруппы из разных параллелей."
        return form


@admin.register(Enrollment)
class EnrollmentAdmin(SoftDeleteAdminMixin, ClassGroupCategoryMixin, admin.ModelAdmin):
    list_display = (
        "student_name", "student_avatar", "class_group", "class_group_category",
        "academic_year", "status_badge", "start_date", "end_date", "days_enrolled"
    )
    list_display_links = ("student_name",)
    list_filter = (
        "status", "class_group__category", "class_group__academic_year",
        "class_group__grade_level", "class_group",
    )
    search_fields = (
        "student__user__first_name",
        "student__user__last_name",
        "student__user__username",
        "student__user__email",
    )
    ordering = ("-class_group__academic_year__year", "class_group", "student__user__last_name")
    raw_id_fields = ("student",)
    date_hierarchy = "start_date"
    list_per_page = 30
    actions = [
        'activate_selected', 'transfer_selected', 'graduate_selected',
        'withdraw_selected', 'bulk_create_enrollments'
    ]

    fieldsets = (
        ("Студент и класс", {
            "fields": ("student", "class_group")
        }),
        ("Статус зачисления", {
            "fields": ("status", "start_date", "end_date")
        }),
        ("Примечания", {
            "fields": ("notes",),
            "classes": ("collapse",)
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'student', 'student__user', 'class_group', 'class_group__grade_level',
            'class_group__academic_year',
        )

    def student_name(self, obj):
        return obj.student.user.get_full_name() or obj.student.user.username
    student_name.short_description = "Студент"
    student_name.admin_order_field = "student__user__last_name"

    def student_avatar(self, obj):
        if obj.student.user.avatar:
            return format_html(
                '<img src="{}" style="width: 30px; height: 30px; border-radius: 50%; object-fit: cover;" />',
                obj.student.user.avatar.url
            )
        return "—"
    student_avatar.short_description = ""

    def status_badge(self, obj):
        status_colors = {
            'active': ('#28a745', 'white'),
            'transferred': ('#ffc107', 'black'),
            'graduated': ('#17a2b8', 'white'),
            'withdrawn': ('#dc3545', 'white'),
            'on_leave': ('#6c757d', 'white'),
        }
        bg, fg = status_colors.get(obj.status, ('#6c757d', 'white'))
        return format_html(
            '<span style="background: {}; color: {}; padding: 3px 10px; border-radius: 4px; font-size: 11px; font-weight: 500;">{}</span>',
            bg, fg, obj.get_status_display()
        )
    status_badge.short_description = "Статус"
    status_badge.admin_order_field = "status"

    def days_enrolled(self, obj):
        if obj.start_date:
            from django.utils import timezone
            end = obj.end_date or timezone.now().date()
            days = (end - obj.start_date).days
            return f"{days} дн."
        return "—"
    days_enrolled.short_description = "Дней"

    # Bulk Actions
    @admin.action(description="Активировать выбранные зачисления")
    def activate_selected(self, request, queryset):
        # Saved one by one so the "one major class group" rule is enforced.
        updated = 0
        skipped = []
        for enrollment in queryset.select_related('class_group', 'student__user'):
            enrollment.status = 'active'
            try:
                enrollment.save(update_fields=['status'])
            except ValidationError as e:
                skipped.append(f"{enrollment.student}: {'; '.join(e.messages)}")
                continue
            updated += 1

        self.message_user(request, f"Активировано {updated} зачислений.")
        if skipped:
            self.message_user(
                request, "Не активированы: " + " | ".join(skipped), messages.WARNING
            )

    @admin.action(description="Перевести (transferred)")
    def transfer_selected(self, request, queryset):
        from django.utils import timezone
        updated = queryset.update(status='transferred', end_date=timezone.now().date())
        self.message_user(request, f"Переведено {updated} студентов.")

    @admin.action(description="Выпустить (graduated)")
    def graduate_selected(self, request, queryset):
        from django.utils import timezone
        updated = queryset.update(status='graduated', end_date=timezone.now().date())
        self.message_user(request, f"Выпущено {updated} студентов.")

    @admin.action(description="Отчислить (withdrawn)")
    def withdraw_selected(self, request, queryset):
        from django.utils import timezone
        updated = queryset.update(status='withdrawn', end_date=timezone.now().date())
        self.message_user(request, f"Отчислено {updated} студентов.")

    @admin.action(description="Массовое зачисление студентов")
    def bulk_create_enrollments(self, request, queryset):
        """Redirect to bulk enrollment page."""
        from django.http import HttpResponseRedirect
        from django.urls import reverse

        selected = queryset.values_list('student_id', flat=True)
        request.session['bulk_enroll_students'] = list(selected)
        return HttpResponseRedirect(reverse('admin_bulk_enroll_form'))
