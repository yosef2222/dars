from django.db import migrations


def initial_programs(apps, schema_editor):
    Subject = apps.get_model("catalog", "Subject")
    Program = apps.get_model("catalog", "Program")
    rows = [
        ("mathematics", "Mathematics", "الرياضيات", "math-foundations", "Mathematics foundations", "أساسيات الرياضيات", "Build a clear understanding of numbers, algebra and problem solving.", "ابنِ فهمًا واضحًا للأعداد والجبر وحل المسائل."),
        ("english", "English", "اللغة الإنجليزية", "english-conversation", "English conversation", "المحادثة باللغة الإنجليزية", "Practise everyday conversation and build confidence speaking English.", "تدرّب على المحادثة اليومية وعزز ثقتك بالتحدث باللغة الإنجليزية."),
        ("arabic", "Arabic", "اللغة العربية", "arabic-reading", "Arabic reading", "القراءة باللغة العربية", "Develop reading fluency and understanding with individual guidance.", "طوّر طلاقة القراءة والفهم مع إرشاد فردي."),
    ]
    for slug, en, ar, pslug, pen, par, den, dar in rows:
        subject, _ = Subject.objects.get_or_create(slug=slug, defaults={"name_en": en, "name_ar": ar})
        Program.objects.get_or_create(slug=pslug, defaults={"subject": subject, "name_en": pen, "name_ar": par, "description_en": den, "description_ar": dar, "duration_minutes": 50})


class Migration(migrations.Migration):
    dependencies = [("catalog", "0001_initial")]
    operations = [migrations.RunPython(initial_programs, migrations.RunPython.noop)]
