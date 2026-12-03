from django.db import migrations


def sample_templates(apps, schema_editor):
    Template = apps.get_model("contracts", "ContractTemplate")
    en = """Educational sample for the graduation project. Replace and approve the terms before real use.

Reference: ${reference}
Issue date: ${issued_on}

Teacher: ${teacher_name}
Email: ${teacher_email}
Address: ${teacher_address}
Country of residence: ${teacher_country}

Cooperation: individual online lessons through the Dars platform.
Agreed teacher fee: ${rate} ${currency} per ${lesson_minutes}-minute lesson.
Agreement period: ${starts_on} to ${ends_on}.

Lesson results and any no-shows are reviewed under the platform's separately agreed lesson policy. An accrual is not a bank payout.

This file records the data and proposed fee of this template version. Online agreement is recorded separately from the signed copy.

Teacher signature: ____________________
Platform representative: ______________
Date: ________________________________
"""
    ar = """نموذج تعليمي لمشروع التخرج. يجب استبدال الشروط واعتمادها قبل الاستخدام الفعلي.

المرجع: ${reference}
تاريخ الإصدار: ${issued_on}

المعلم: ${teacher_name}
البريد الإلكتروني: ${teacher_email}
العنوان: ${teacher_address}
بلد الإقامة: ${teacher_country}

نطاق التعاون: دروس فردية عبر الإنترنت من خلال منصة درس.
أجر المعلم المتفق عليه: ${rate} ${currency} لكل درس مدته ${lesson_minutes} دقيقة.
مدة الاتفاقية: من ${starts_on} إلى ${ends_on}.

تُراجع نتائج الدروس وحالات الغياب وفق سياسة الدروس المتفق عليها بصورة مستقلة. تسجيل المستحقات لا يعني إجراء تحويل مصرفي.

يسجل هذا الملف البيانات والأجر المقترح لنسخة القالب هذه. يُسجل الإقرار عبر الإنترنت بصورة منفصلة عن النسخة الموقعة.

توقيع المعلم: ____________________
ممثل المنصة: _____________________
التاريخ: _________________________
"""
    for language, title, body in [("en", "Teaching agreement - educational sample", en), ("ar", "اتفاقية التدريس - نموذج تعليمي", ar)]:
        Template.objects.get_or_create(code=f"teaching-{language}", version=1, defaults={"language": language, "title": title, "body": body})


class Migration(migrations.Migration):
    dependencies = [("contracts", "0001_initial")]
    operations = [migrations.RunPython(sample_templates, migrations.RunPython.noop)]
