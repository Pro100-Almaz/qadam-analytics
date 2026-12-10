from django.urls import path

from apps.home.api import views
from apps.home.api.views import admin_analytics
from apps.home.api.views.teacher_statistics import TeacherStatisticsAPIView
from apps.home.api.views.homeroom_records import HomeroomClassList, HomeroomOfferings, HomeroomRecords
from apps.home.api.views.parent_directory import ParentDirectory, ParentProfile

app_name = 'home-api'

urlpatterns = [
    # Dashboard
    path('dashboard/stats/', views.DashboardStatsAPIView.as_view(), name='dashboard-stats'),
    path('dashboard/teacher-workload/', views.TeacherWorkloadAPIView.as_view(), name='teacher-workload'),

    path('analytics/admin/teacher-fill/', admin_analytics.TeacherFillRates.as_view(), name='analytics-teacher-fill'),
    path('analytics/admin/student-attendance/', admin_analytics.StudentAttendance.as_view(), name='analytics-student-attendance'),
    path('analytics/admin/assignment-results/', admin_analytics.AssignmentResults.as_view(), name='analytics-assignment-results'),
    path('analytics/admin/teaching-workload/', admin_analytics.TeachingWorkload.as_view(), name='analytics-teaching-workload'),
    # Academic years & class groups
    path('academic-years/', views.AcademicYearListAPIView.as_view(), name='academic-years'),
    path('class-groups/', views.ClassGroupListAPIView.as_view(), name='class-groups'),

    # GET /api/v1/class-groups/<id>/minor-groups/  the подгруппы bound to one
    #                                    class group; empty if it has none
    path(
        'class-groups/<int:pk>/minor-groups/',
        views.ClassGroupMinorGroupListAPIView.as_view(),
        name='class-group-minor-groups',
    ),

    # GET /api/v1/class-groups/<id>/students/  the students enrolled in one
    #                                    class group or подгруппа;
    #                                    filter: status (default active, or all)
    path(
        'class-groups/<int:pk>/students/',
        views.ClassGroupStudentListAPIView.as_view(),
        name='class-group-students',
    ),

    # Students — self-service (must be before <int:pk> routes)
    path('students/me/subjects/', views.StudentMySubjectsAPIView.as_view(), name='student-my-subjects'),
    path('students/me/teachers/', views.StudentMyTeachersAPIView.as_view(), name='student-my-teachers'),
    path('students/me/classmates/', views.StudentClassmatesAPIView.as_view(), name='student-classmates'),

    # Students
    path('students/', views.StudentListAPIView.as_view(), name='student-list'),
    path('students/<int:pk>/', views.StudentDetailAPIView.as_view(), name='student-detail'),
    path('students/<int:pk>/update/', views.StudentProfileUpdateAPIView.as_view(), name='student-update'),
    # GET /api/v1/students/<user_id>/overview/?quarter=N  (spec 0019)
    path('students/<int:pk>/overview/', views.StudentOverviewAPIView.as_view(), name='student-overview'),
    # GET /api/v1/students/<student_pk>/psychological-states/?name=  (spec 0019)
    path(
        'students/<int:pk>/psychological-states/',
        views.StudentPsychologicalStateListAPIView.as_view(),
        name='student-psychological-states',
    ),
    path(
        'students/<int:pk>/psychological-state/',
        views.PsychologicalStateCreateAPIView.as_view(),
        name='psychological-state-create',
    ),
    path(
        'psychological-states/<int:pk>/',
        views.PsychologicalStateDeleteAPIView.as_view(),
        name='psychological-state-delete',
    ),
    path(
        'psychological-state-templates/',
        views.PsychologicalStateTemplateListAPIView.as_view(),
        name='psychological-state-templates',
    ),

    # Teachers
    path('teachers/', views.TeacherListAPIView.as_view(), name='teacher-list'),
    path('teachers/<int:pk>/', views.TeacherDetailAPIView.as_view(), name='teacher-detail'),
    path('teachers/<int:pk>/statistics/', TeacherStatisticsAPIView.as_view(), name='teacher-statistics'),
    path('teachers/<int:pk>/update/', views.TeacherProfileUpdateAPIView.as_view(), name='teacher-update'),
    path('parent/teachers/', views.ParentTeacherListAPIView.as_view(), name='parent-teacher-list'),

    # Subjects
    path('subjects/', views.SubjectListAPIView.as_view(), name='subject-list'),
    path('subjects/new/', views.SubjectCreateAPIView.as_view(), name='subject-create'),
    path('subjects/<int:pk>/', views.SubjectDetailAPIView.as_view(), name='subject-detail'),
    path('subjects/<int:pk>/grades/', views.SubjectGradesAPIView.as_view(), name='subject-grades'),
    path('subjects/<int:pk>/status/', views.SubjectStatusAPIView.as_view(), name='subject-status'),
    path('subjects/<int:pk>/delete/', views.SubjectDeleteAPIView.as_view(), name='subject-delete'),
    path('my-subjects/', views.MySubjectsListAPIView.as_view(), name='my-subjects'),

    # Admin
    path('admin/rollover-year/', views.RolloverAcademicYearAPIView.as_view(), name='rollover-year'),

    # Enrollments
    path('enrollments/', views.EnrollmentListAPIView.as_view(), name='enrollment-list'),

    path('parents/', ParentDirectory.as_view(), name='parent-directory'),
    path('parents/<int:user_id>/', ParentProfile.as_view(), name='parent-profile'),

    # Parent self-service
    path('parents/me/children/', views.ParentChildrenListAPIView.as_view(), name='parent-children'),
    path('parents/me/children/<int:student_pk>/', views.ParentChildDetailAPIView.as_view(), name='parent-child-detail'),
    path('parents/me/children/<int:student_pk>/subjects/<int:subject_pk>/', views.ParentChildSubjectDetailAPIView.as_view(), name='parent-child-subject-detail'),
    path('parents/me/teachers/', views.ParentTeachersAPIView.as_view(), name='parent-my-teachers'),

    # ── Subject assignments ──
    # GET  /api/v1/subject-assignments/  role-scoped list, a teacher's own
    #                                    offerings only; filters: offering,
    #                                    subject, class_group, academic_year,
    #                                    category, quarter, date, date_from,
    #                                    date_to
    # POST /api/v1/subject-assignments/  create one in an offering you teach
    path(
        'subject-assignments/',
        views.SubjectAssignmentListCreateAPIView.as_view(),
        name='subject-assignment-list-create',
    ),

    # GET /api/v1/assignment-categories/  categories managed in /admin/
    path(
        'assignment-categories/',
        views.AssignmentCategoryListAPIView.as_view(),
        name='assignment-category-list',
    ),

    # GET    /api/v1/subject-assignments/<pk>/  single assignment
    # PATCH  /api/v1/subject-assignments/<pk>/  change title / category / max_grade / date / quarter
    # DELETE /api/v1/subject-assignments/<pk>/  delete it and its grades; a homework
    #                                   one is 400: delete the homework instead
    path(
        'subject-assignments/<int:pk>/',
        views.SubjectAssignmentDetailAPIView.as_view(),
        name='subject-assignment-detail',
    ),

    # GET /api/v1/my-class/subject-assignments/  every assignment set to the
    #                                    caller's homeroom class, all subjects
    path(
        'my-class/subject-assignments/',
        views.HomeroomSubjectAssignmentListAPIView.as_view(),
        name='homeroom-subject-assignment-list',
    ),

    # GET  /api/v1/subject-assignments/<assignment_id>/grades/  role-scoped list
    # POST /api/v1/subject-assignments/<assignment_id>/grades/  grade a student
    path(
        'subject-assignments/<int:assignment_id>/grades/',
        views.SubjectAssignmentGradeListCreateAPIView.as_view(),
        name='subject-assignment-grade-list-create',
    ),

    # ── Subject grades ──
    # GET /api/v1/teachers/my-class/subject-grades/  every grade of the
    #                                    caller's homeroom class, all subjects
    path(
        'teachers/my-class/subject-grades/',
        views.HomeroomSubjectGradeListAPIView.as_view(),
        name='homeroom-subject-grade-list',
    ),

    # GET /api/v1/subject-grades/  every grade the caller may see, assignment
    #                              inlined; filters: student, assignment,
    #                              offering, subject, class_group,
    #                              academic_year, category, quarter, date,
    #                              date_from, date_to
    path(
        'subject-grades/',
        views.SubjectGradeListAPIView.as_view(),
        name='subject-grade-list',
    ),

    # GET    /api/v1/subject-grades/<pk>/  single grade
    # PATCH  /api/v1/subject-grades/<pk>/  change grade / comments
    # DELETE /api/v1/subject-grades/<pk>/  remove the grade
    path(
        'subject-grades/<int:pk>/',
        views.SubjectGradeDetailAPIView.as_view(),
        name='subject-grade-detail',
    ),

    # GET /api/v1/offerings/<offering_id>/subject-grades/  every assignment of
    #     the offering with its grades nested; role-scoped (spec 0009)
    path(
        'offerings/<int:offering_id>/subject-grades/',
        views.OfferingSubjectGradeListAPIView.as_view(),
        name='offering-subject-grades',
    ),

    # ── Quarter grades ──
    # GET /api/v1/teachers/my-class/quarter-grades/  every quarter grade of the
    #                                    caller's homeroom class, all subjects
    path(
        'teachers/my-class/quarter-grades/',
        views.HomeroomQuarterGradeListAPIView.as_view(),
        name='homeroom-quarter-grade-list',
    ),

    # GET    /api/v1/offerings/<offering_id>/quarter-grades/  any staff member
    # POST   /api/v1/offerings/<offering_id>/quarter-grades/  {quarter, grades}
    # PATCH  /api/v1/offerings/<offering_id>/quarter-grades/  {quarter, grades}
    # DELETE /api/v1/offerings/<offering_id>/quarter-grades/  {quarter, students}
    # Writes: teachers of the offering only (spec 0008)
    path(
        'offerings/<int:offering_id>/quarter-grades/',
        views.OfferingQuarterGradeAPIView.as_view(),
        name='offering-quarter-grades',
    ),

    # Teacher dashboards (role-specific)
    path('teacher/dashboard/', views.TeacherRoleDashboardAPIView.as_view(), name='teacher-dashboard'),
    # GET /api/v1/teacher/offerings/  offerings the caller teaches, nothing
    #     else — not their homeroom class's. Filters: academic_year,
    #     include_empty (spec 0012)
    path('teacher/offerings/', views.TeacherOfferingListAPIView.as_view(), name='teacher-offering-list'),
    # GET /api/v1/homeroom/my-class/  the caller's homeroom class: students
    #     with cross-subject grades, and the class's offerings (spec 0012)
    path('homeroom/my-classes/', HomeroomClassList.as_view(), name='homeroom-classes'),
    path('homeroom/my-classes/<int:pk>/offerings/', HomeroomOfferings.as_view(), name='homeroom-offerings'),
    path('homeroom/my-classes/<int:pk>/records/', HomeroomRecords.as_view(), name='homeroom-records'),
    path('homeroom/my-class/', views.HomeroomMyClassAPIView.as_view(), name='homeroom-my-class'),
    path('teacher/psychologist/', views.PsychologistDashboardAPIView.as_view(), name='psychologist-dashboard'),
    path(
        'teacher/psychologist/students/<int:pk>/',
        views.PsychologistStudentDetailAPIView.as_view(),
        name='psychologist-student-detail',
    ),
    path('teacher/my-classes/', views.TeacherMyClassesAPIView.as_view(), name='teacher-my-classes'),
    path(
        'teacher/my-classes/<int:class_group_id>/students/',
        views.TeacherClassStudentsAPIView.as_view(),
        name='teacher-class-students',
    ),
]
