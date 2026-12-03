"""Add isolated historical fixtures; never rewrite existing lesson decisions."""
import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from catalog.models import TeacherOffering
from classroom.management.commands import seed_manual_demo
from core.audit import record
from payments.models import LessonCredit
from payments.providers import require_demo
from payments.services import create_order, simulate_payment
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import book_slot, overlap, publish_slot
from lessons.models import PresenceEvent
from lessons.services import act


class Command(BaseCommand):
    help = "Prepare clearly marked outcome, support and accrual fixtures for the local manual accounts."

    def add_arguments(self, parser):
        parser.add_argument("--corrections", action="store_true")

    def handle(self, *args, **options):
        require_demo()
        if not settings.DEBUG or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
            raise CommandError("Use the local demo database only.")
        path = seed_manual_demo.demo_folder() / "data.json"
        if not path.exists():
            raise CommandError("Run seed_manual_demo first.")
        data = json.loads(path.read_text(encoding="utf-8"))
        users = {}
        for key in ("student", "teacher", "support"):
            account = data["accounts"][key]
            users[key] = User.objects.get(pk=account["id"], email=f"{key}-manual@example.test", is_active=True)
        if options["corrections"]:
            users["admin"] = User.objects.get(pk=data["accounts"]["admin"]["id"], email="admin-manual@example.test", is_active=True)
        offering = TeacherOffering.objects.filter(teacher=users["teacher"], published=True).first()
        if not offering:
            raise CommandError("No manual teacher offering is available.")
        fixtures = data.setdefault("outcomes", {})
        scenarios = ["awaiting_confirmation", "dispute", "absence_review", "completed", "teacher_no_show", "late_cancellation", "dispute_open"]
        if options["corrections"]:
            scenarios += ["correction_ready", "correction_reversed", "correction_restored", "correction_browser"]
        for index, key in enumerate(scenarios):
            token = uuid.uuid5(uuid.NAMESPACE_URL, "dars-manual-outcome:" + str(path.resolve()) + ":" + key)
            existing = Booking.objects.filter(request_token=token).first()
            if existing:
                if not existing.is_demo or existing.student_id != users["student"].pk or existing.teacher_id != users["teacher"].pk:
                    raise CommandError("Fixture ownership mismatch; existing data preserved.")
                booking = existing
            else:
                with transaction.atomic():
                    start = (timezone.now() + timedelta(days=30, hours=index * 2)).replace(second=0, microsecond=0)
                    while overlap(AvailabilitySlot.objects.filter(teacher=users["teacher"], withdrawn_at__isnull=True), start, start + timedelta(minutes=50)).exists():
                        start += timedelta(hours=2)
                    slot = publish_slot(users["teacher"], start, 50)
                    order = create_order(users["student"], offering.pk, users["student"].pk, uuid.uuid4())
                    simulate_payment(users["student"], order.pk, "approved")
                    credit = LessonCredit.objects.get(order=order)
                    booking = book_slot(users["student"], credit.pk, slot.pk, token)
                    # Only newly created demo fixtures are placed in the past.
                    past = (timezone.now() - timedelta(days=3, hours=index * 2)).replace(second=0, microsecond=0)
                    while overlap(AvailabilitySlot.objects.filter(teacher=users["teacher"], withdrawn_at__isnull=True), past, past + timedelta(minutes=50)).exists():
                        past -= timedelta(hours=2)
                    end = past + timedelta(minutes=50)
                    AvailabilitySlot.objects.filter(pk=slot.pk).update(starts_at=past, ends_at=end)
                    Booking.objects.filter(pk=booking.pk).update(starts_at=past, ends_at=end)
                    booking.refresh_from_db()
                    for person in (users["student"], users["teacher"]):
                        if key == "teacher_no_show" and person.pk == users["teacher"].pk:
                            continue
                        for kind, instant in [("participant_joined", past), ("participant_left", end)]:
                            PresenceEvent.objects.create(id=uuid.uuid4(), booking=booking, participant=person, kind=kind,
                                room_sid="synthetic-room", participant_sid="synthetic-participant", occurred_at=instant,
                                digest="synthetic", is_synthetic=True)
                    if key in {"awaiting_confirmation", "dispute", "dispute_open", "completed"} or key.startswith("correction_"):
                        act(users["teacher"], booking.pk, "propose", 0, "completed", "Synthetic demo: teacher report for manual testing.")
                    if key in {"dispute", "dispute_open"}:
                        act(users["student"], booking.pk, "dispute", 1, note="Synthetic demo: the connection was interrupted; please review.")
                    elif key == "completed" or key.startswith("correction_"):
                        act(users["student"], booking.pk, "confirm", 1)
                        if key in {"correction_reversed", "correction_restored"}:
                            from lessons.corrections import correct
                            correct(users["admin"], booking.pk, 2, "technical_cancelled", "Synthetic demo: new evidence justified returning the lesson.",
                                uuid.uuid5(token, "reverse"))
                            if key == "correction_restored":
                                correct(users["admin"], booking.pk, 3, "completed", "Synthetic demo: the technical issue was disproved after a second review.",
                                    uuid.uuid5(token, "restore"))
                    elif key == "teacher_no_show":
                        act(users["support"], booking.pk, "resolve", 0, "teacher_no_show", "Synthetic demo: reviewed teacher absence; release the lesson.")
                    elif key == "late_cancellation":
                        Booking.objects.filter(pk=booking.pk).update(cancellation_requested_at=past - timedelta(hours=2), cancellation_request_reason="Synthetic demo: cancellation requested two hours before the lesson.")
                    record(users["support"], "demo_outcome_prepared", booking, synthetic_fixture=True, scenario=key)
            fixtures[key] = {"booking_id": str(booking.pk), "url": reverse("lesson_result", args=[booking.pk])}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
        guide = seed_manual_demo.demo_folder() / "OUTCOMES.md"
        lines = ["# Результаты занятий: ручная проверка", "", "Все уроки, присутствие, оплата и начисления здесь — синтетические демонстрационные данные.", "Аккаунты и пароли: START-HERE.md. Повторный посев сохраняет принятые решения.", "", "Ученик подтверждает awaiting_confirmation; в dispute_open можно проверить работу поддержки.", "Случай dispute использован при браузерной проверке: решение о техническом сбое уже принято, единица доступна.", "Преподаватель отправляет результат absence_review. Поддержка разбирает late_cancellation.", "После решения сравните статус единицы занятия и начисления преподавателя.", ""]
        lines += [f"- {key}: http://127.0.0.1:8765{value['url']}" for key, value in fixtures.items()]
        lines += ["", "Поддержка: http://127.0.0.1:8765/lessons/support/", "Начисления: http://127.0.0.1:8765/lessons/earnings/", "", "Нет автоматического подтверждения по таймеру и настоящих банковских выплат."]
        guide.write_text("\n".join(lines), encoding="utf-8")
        self.stdout.write("Outcome fixtures ready: .local/manual-test/OUTCOMES.md")
