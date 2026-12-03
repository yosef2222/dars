"""Separate synthetic fixtures; rerunning preserves user reviews and moderation."""
import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from catalog.models import TeacherOffering
from classroom.management.commands import seed_manual_demo
from core.audit import record
from lessons.services import act
from payments.models import LessonCredit
from payments.providers import require_demo
from payments.services import create_order, simulate_payment
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import book_slot, overlap, publish_slot
from reviews.models import Review, ReviewReport
from reviews.services import moderate, report, submit


class Command(BaseCommand):
    help = "Prepare local review, moderation, rating and report examples without replacing manual decisions."

    def handle(self, *args, **options):
        require_demo()
        if not settings.DEBUG or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
            raise CommandError("Use the local demo database only.")
        path = seed_manual_demo.demo_folder() / "data.json"
        if not path.exists():
            raise CommandError("Run seed_manual_demo first.")
        call_command("seed_outcome_demo", stdout=self.stdout)
        data = json.loads(path.read_text(encoding="utf-8"))
        users = {}
        for key in ("student", "teacher", "admin"):
            users[key] = User.objects.get(pk=data["accounts"][key]["id"], email=f"{key}-manual@example.test", is_active=True)
        offering = TeacherOffering.objects.filter(teacher=users["teacher"], published=True).first()
        if offering is None:
            raise CommandError("No manual teaching offering is available.")
        examples = [
            ("write", None, "", None),
            ("pending", 4, "Clear steps and useful exercises. شرح واضح وتمارين مفيدة.", None),
            ("positive", 5, "Patient explanations helped me understand fractions. شرح صبور ساعدني على فهم الكسور.", "published"),
            ("critical", 3, "The pace was too fast for me. I would like more examples. كان الشرح سريعًا وأحتاج إلى أمثلة أكثر.", "published"),
            ("hidden", 1, "Synthetic private-content example, hidden for moderation testing.", "hidden"),
            ("reported", 4, "Good practice. I would like more homework. تدريب جيد وأرغب في واجبات أكثر.", "published"),
        ]
        fixtures = data.setdefault("reviews", {})
        for index, (key, rating, text, decision) in enumerate(examples):
            token = uuid.uuid5(uuid.NAMESPACE_URL, "dars-review-demo:" + str(path.resolve()) + ":" + key)
            booking = Booking.objects.filter(request_token=token).first()
            if booking:
                if not booking.is_demo or booking.student_id != users["student"].pk or booking.teacher_id != users["teacher"].pk:
                    raise CommandError("Review fixture ownership mismatch; existing data preserved.")
            else:
                with transaction.atomic():
                    start = (timezone.now() + timedelta(days=45, hours=index * 2)).replace(second=0, microsecond=0)
                    while overlap(AvailabilitySlot.objects.filter(teacher=users["teacher"], withdrawn_at__isnull=True), start, start + timedelta(minutes=50)).exists():
                        start += timedelta(hours=2)
                    slot = publish_slot(users["teacher"], start, 50)
                    order = create_order(users["student"], offering.pk, users["student"].pk, uuid.uuid4())
                    simulate_payment(users["student"], order.pk, "approved")
                    booking = book_slot(users["student"], LessonCredit.objects.get(order=order).pk, slot.pk, token)
                    past = (timezone.now() - timedelta(days=5, hours=index * 2)).replace(second=0, microsecond=0)
                    while overlap(AvailabilitySlot.objects.filter(teacher=users["teacher"], withdrawn_at__isnull=True), past, past + timedelta(minutes=50)).exists():
                        past -= timedelta(hours=2)
                    end = past + timedelta(minutes=50)
                    AvailabilitySlot.objects.filter(pk=slot.pk).update(starts_at=past, ends_at=end)
                    Booking.objects.filter(pk=booking.pk).update(starts_at=past, ends_at=end)
                    act(users["teacher"], booking.pk, "propose", 0, "completed", "Synthetic review fixture: lesson completed.")
                    act(users["student"], booking.pk, "confirm", 1)
                    if rating is not None:
                        item = submit(users["student"], booking.pk, rating, text)
                        if decision:
                            moderate(users["admin"], item.pk, decision, 0,
                                "Synthetic moderation: private-content example." if decision == "hidden" else "Synthetic moderation: feedback is suitable for publication, including criticism.")
                        if key == "reported":
                            report(users["teacher"], item.pk, "Synthetic report: please check whether this comment describes the right lesson.")
                    record(users["admin"], "demo_review_prepared", booking, synthetic_fixture=True, scenario=key)
            item = Review.objects.filter(booking=booking).first()
            fixtures[key] = {"booking_id": str(booking.pk), "write_url": reverse("write_review", args=[booking.pk])}
            if item:
                fixtures[key].update(review_id=str(item.pk), moderation_url=reverse("review_moderation_detail", args=[item.pk]))
                complaint = ReviewReport.objects.filter(review=item).first()
                if complaint:
                    fixtures[key]["report_url"] = reverse("review_report_detail", args=[complaint.pk])
        data["urls"]["public_teacher"] = reverse("public_teacher", args=[users["teacher"].pk])
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
        lines = ["# Отзывы и рейтинг: ручная проверка", "", "Логины и пароли: START-HERE.md. Все отзывы, занятия, оплаты и начисления синтетические.",
            "Повторный посев сохраняет отправленные отзывы, решения модерации и ответы поддержки.", "", "1. Ученик: откройте write и отправьте отзыв. Он появится в очереди модератора.",
            "2. Администратор: опубликуйте pending либо скройте опубликованный отзыв с причиной.",
            "3. Откройте профиль преподавателя: рейтинг учитывает только опубликованные отзывы. Демонстрационный рейтинг показан отдельно.",
            "4. Преподаватель видит полученные отзывы. Поддержка разбирает обращение reported без изменения оценки.", ""]
        for key, value in fixtures.items():
            lines.append(f"- {key}: http://127.0.0.1:8765{value['write_url']}")
            for route in ("moderation_url", "report_url"):
                if route in value:
                    lines.append(f"  - {route}: http://127.0.0.1:8765{value[route]}")
        lines += ["", "Профиль: http://127.0.0.1:8765" + data["urls"]["public_teacher"], "Модерация: http://127.0.0.1:8765/reviews/moderation/", "Обращения: http://127.0.0.1:8765/reviews/reports/", "", "Сквозной сценарий от анкеты до отзыва: docs/17-full-journey-manual.md."]
        (path.parent / "REVIEWS.md").write_text("\n".join(lines), encoding="utf-8")
        self.stdout.write("Review fixtures ready: .local/manual-test/REVIEWS.md")
