from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("create/", views.create_doc, name="create_doc"),
    path("accounts/signup/", views.signup, name="signup"),
    path("invite/<str:token>/", views.accept_invite, name="accept_invite"),
    path("doc/<int:doc_id>/", views.doc_view, name="doc_view"),
    path("doc/<int:doc_id>/share/", views.share_doc, name="share_doc"),
    path("doc/<int:doc_id>/export/", views.export_docx, name="export_docx"),
    path("doc/<int:doc_id>/upload-image/", views.upload_image, name="upload_image"),
]
