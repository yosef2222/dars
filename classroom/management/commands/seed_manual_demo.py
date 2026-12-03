"""Complete, repeatable fixtures for a human testing the local application."""
import hashlib
import io
import json
import secrets
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from reportlab.pdfgen import canvas

from accounts.models import GuardianInvitation, GuardianLink, StudentProfile, TeacherProfile, User
from accounts.services import accept_parent
from catalog.models import Program
from catalog.services import save_offering
from classroom.provider import require_configuration
from contracts.models import ContractTemplate
from contracts.services import activate_contract, agree_contract, current_contracts, generate_contract, record_signed_copy
from core.audit import record
from core.dates import market_today
from core.uploads import check_upload
from payments.models import LessonCredit, Order
from payments.services import create_order, simulate_payment
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import book_slot, overlap, participants_busy, publish_slot
from teachers.models import ApplicationStatus
from teachers.services import add_document, own_application, review_application, save_draft, submit_application


def demo_folder():
    return Path(settings.BASE_DIR) / ".local" / "manual-test"


def sample_pdf(title):
    output = io.BytesIO()
    pdf = canvas.Canvas(output)
    pdf.drawString(45, 780, title)
    pdf.drawString(45, 750, "LOCAL MANUAL TEST / NO REAL QUALIFICATION OR SIGNATURE")
    pdf.save()
    return output.getvalue()


class Command(BaseCommand):
    help = "Seed all local manual-test roles, teacher documents, purchases, slots and a classroom available now. Keeps existing user progress."

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.PAYMENTS_MODE != "demo" or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
            raise CommandError("Manual fixtures require DEBUG, demo payments and a localhost database.")
        require_configuration()
        self.folder = demo_folder()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "data.json"
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"version": 1, "accounts": {}, "fixtures": {}}
        if self.data.get("version") != 1:
            raise CommandError("Unsupported manual fixture manifest; it was preserved.")
        # A privileged demo login must never take over a pre-existing account.
        for key in ("student", "teacher", "parent", "admin", "support", "applicant"):
            existing = User.objects.filter(email=f"{key}-manual@example.test").first()
            saved = self.data["accounts"].get(key)
            if existing and (not saved or saved.get("id") != existing.pk):
                raise CommandError(f"Reserved manual-test email {key}-manual@example.test already exists outside this manifest; unchanged.")
        users = {}
        for key, role, name in (
            ("student", "student", "Manual demo student / طالب تجريبي"),
            ("teacher", "teacher_candidate", "Manual demo teacher / معلم تجريبي"),
            ("parent", "guardian", "Manual demo parent / ولي أمر تجريبي"),
            ("admin", "administrator", "Manual demo administrator / مسؤول تجريبي"),
            ("support", "support", "Manual demo support / دعم تجريبي"),
            ("applicant", "teacher_candidate", "Manual demo applicant / متقدم تجريبي"),
        ):
            users[key] = self.account(key, role, name)
        student, teacher, parent, admin = (users[key] for key in ("student", "teacher", "parent", "admin"))
        StudentProfile.objects.get_or_create(user=student, defaults={"learning_goals": "Manual test: buy a lesson, book it and join a video classroom."})
        for key in ("teacher", "applicant"):
            TeacherProfile.objects.get_or_create(user=users[key], defaults={"introduction": "Clearly marked local demonstration account. Arabic and English lessons."})
        program = Program.objects.get(slug="math-foundations")
        qualification = sample_pdf("DEMONSTRATION QUALIFICATION - NOT A REAL CERTIFICATE")
        signed = sample_pdf("SIMULATED SIGNED COPY - NOT A REAL SIGNATURE")
        (self.folder / "demo-qualification.pdf").write_bytes(qualification)
        (self.folder / "demo-signed-copy.pdf").write_bytes(signed)
        for key in ("teacher", "applicant"):
            user = users[key]
            application = own_application(user)
            if application.status == ApplicationStatus.DRAFT and application.revision == 0 and not application.documents.exists():
                save_draft(user, {"public_name": user.full_name, "biography": "Manual testing of the graduation project. Test data only. بيانات تجريبية لمشروع التخرج.",
                    "education": "Example qualification for local testing only.", "experience_years": 3, "teaching_languages": ["ar", "en"],
                    "subjects": [program.subject], "legal_name": user.full_name, "address": "Example training address, Muscat", "country": "OM"})
                add_document(user, "qualification", check_upload(SimpleUploadedFile("demo-qualification.pdf", qualification)))
            if key == "teacher":
                application.refresh_from_db()
                if application.status == ApplicationStatus.DRAFT and application.revision == 0:
                    submit_application(user)
                    review_application(admin, application.pk, ApplicationStatus.UNDER_REVIEW)
                    review_application(admin, application.pk, ApplicationStatus.APPROVED, "Synthetic approval for a local manual test.")
                application.refresh_from_db()
                if application.status != ApplicationStatus.APPROVED:
                    raise CommandError("The manual teacher application was changed; it was preserved. Review it before reseeding.")
        contracts = {}
        for language in ("en", "ar"):
            template = ContractTemplate.objects.get(code=f"teaching-{language}", version=1)
            contract = teacher.teaching_contracts.filter(template=template).first()
            if contract is None:
                contract = generate_contract(admin, teacher.pk, {"template": template, "rate_per_lesson": Decimal("7.125"), "lesson_minutes": 50, "starts_on": market_today(), "ends_on": None})
            contracts[language] = contract
        contract = contracts["en"]
        if contract.status == "generated":
            agree_contract(teacher, contract.pk)
            contract.refresh_from_db()
        if contract.status == "teacher_accepted":
            record_signed_copy(admin, contract.pk, check_upload(SimpleUploadedFile("demo-signed-copy.pdf", signed), pdf_only=True))
            contract.refresh_from_db()
        if contract.status == "signed":
            activate_contract(admin, contract.pk)
        if not current_contracts(teacher.pk).exists():
            raise CommandError("The manual teaching agreement was ended or changed; it was preserved.")
        # The approved subject is mathematics; both offers must belong to it.
        algebra, _ = Program.objects.get_or_create(slug="manual-algebra-demo", defaults={"subject": program.subject, "name_en": "Algebra / manual demo", "name_ar": "الجبر / تجربة يدوية", "description_en": "A clearly marked program for manual testing.", "description_ar": "برنامج مخصص للاختبار اليدوي.", "duration_minutes": 50})
        offerings = []
        for item, price in ((program, "12.345"), (algebra, "13.500")):
            offering = teacher.offerings.filter(program=item).first()
            if offering is None:
                offering = save_offering(admin, {"teacher": teacher, "program": item, "price": Decimal(price), "published": True})
            offerings.append(offering)
        offering = offerings[0]
        if not GuardianLink.objects.filter(guardian=parent, student=student).exists():
            # Both parties are synthetic accounts: model their acceptance through
            # the normal service without delivering any invitation externally.
            token = secrets.token_urlsafe(32)
            GuardianInvitation.objects.create(guardian=parent, student_email=student.email, token_digest=hashlib.sha256(token.encode()).hexdigest())
            accept_parent(student, token)
            record(parent, "demo_parent_link_prepared", student, synthetic_acceptance=True)
        self.data["fixtures"]["contract_ids"] = {key: str(value.pk) for key, value in contracts.items()}
        self.data["fixtures"]["offering_ids"] = [item.pk for item in offerings]
        self.save()
        for key, outcome in (("paid_order", "approved"), ("failed_order", "declined"), ("cancelled_payment", "cancelled"), ("pending_order", None)):
            existing = Order.objects.filter(pk=self.data["fixtures"].get(key), purchaser=student, is_demo=True).first()
            if existing is None or (key == "pending_order" and existing.status == "pending" and existing.payment.expires_at <= timezone.now()):
                order = self.order(student, student, offering, outcome)
                self.data["fixtures"][key] = str(order.pk)
                self.save()
        if "parent_paid_order" not in self.data["fixtures"]:
            order = self.order(parent, student, offering, "approved")
            self.data["fixtures"]["parent_paid_order"] = str(order.pk)
            self.save()
        self.top_up(student, offering)
        self.prepare_slots(teacher)
        if "future_booking_id" not in self.data["fixtures"]:
            slot = self.free_slot(teacher, timezone.now() + timedelta(days=3))
            booking = book_slot(student, self.credit(student, offering).pk, slot.pk, uuid.uuid4())
            self.data["fixtures"]["future_booking_id"] = str(booking.pk)
            self.save()
        booking = Booking.objects.filter(pk=self.data["fixtures"].get("classroom_booking_id"), teacher=teacher, student=student, is_demo=True, status="confirmed", ends_at__gt=timezone.now()).exclude(classroom__status__in=["closing", "closed"]).first()
        if booking is None:
            with transaction.atomic():
                slot = self.free_slot(teacher, timezone.now() + timedelta(hours=3), reuse=False)
                booking = book_slot(student, self.credit(student, offering).pk, slot.pk, uuid.uuid4())
                # Only this new, marked fixture is moved into the entry window.
                # The public booking rules and all existing lessons stay intact.
                starts = timezone.now().replace(second=0, microsecond=0) + timedelta(minutes=8)
                ends = starts + timedelta(minutes=50)
                if overlap(AvailabilitySlot.objects.filter(teacher=teacher, withdrawn_at__isnull=True).exclude(pk=slot.pk), starts, ends).exists() or participants_busy(teacher.pk, student.pk, starts, ends):
                    raise CommandError("Another manual lesson occupies the immediate test window. It was preserved; finish it before reseeding.")
                AvailabilitySlot.objects.filter(pk=slot.pk).update(starts_at=starts, ends_at=ends)
                Booking.objects.filter(pk=booking.pk).update(starts_at=starts, ends_at=ends)
                record(admin, "demo_classroom_prepared", booking, synthetic_fixture=True, purpose="manual_test")
                booking.refresh_from_db()
            self.data["fixtures"]["classroom_booking_id"] = str(booking.pk)
            self.save()
        self.top_up(student, offering)
        self.data["prepared_at"] = timezone.now().isoformat()
        self.data["classroom_closes_at"] = (booking.ends_at + timedelta(minutes=settings.CLASSROOM_LATE_MINUTES)).isoformat()
        self.data["urls"] = {"home": "/", "login": reverse("login"), "catalog": reverse("catalog"), "purchases": reverse("purchases"), "schedule": reverse("schedule"), "availability": reverse("teacher_availability"), "classroom": reverse("classroom", args=[booking.pk]), "booking": reverse("booking_detail", args=[booking.pk]), "admin": "/admin/", "review": "/teaching/review/"}
        self.save()
        self.write_guide(booking)
        self.stdout.write("Manual test fixtures ready. Credentials and clickable steps: .local/manual-test/START-HERE.md")
        self.stdout.write("Classroom: http://127.0.0.1:8765" + self.data["urls"]["classroom"])
        self.stdout.write("All payments, approvals, signatures and parent acceptance here are clearly marked synthetic demo data.")

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def account(self, key, role, name):
        email = f"{key}-manual@example.test"
        user = User.objects.filter(email=email).first()
        if user is None:
            password = secrets.token_urlsafe(12)
            user = User.objects.create_user(email, password, full_name=name, preferred_language="en", timezone="Asia/Muscat", is_staff=key == "admin", is_superuser=key == "admin")
            user.groups.add(Group.objects.get(name=role))
            self.data["accounts"][key] = {"id": user.pk, "email": email, "password": password}
            self.save()
            record(user, "demo_account_prepared", user, synthetic_fixture=True, role=role)
        if not user.is_active:
            raise CommandError(f"Manual account {email} was deactivated; it was preserved.")
        return user

    def order(self, actor, student, offering, outcome):
        order = create_order(actor, offering.pk, student.pk, uuid.uuid4())
        if outcome:
            simulate_payment(actor, order.pk, outcome)
        return order

    def credit(self, student, offering):
        return LessonCredit.objects.filter(order__student=student, order__offering=offering, order__is_demo=True, order__status="paid", status="available").order_by("created_at").first()

    def top_up(self, student, offering):
        count = LessonCredit.objects.filter(order__student=student, order__offering=offering, order__is_demo=True, order__status="paid", status="available").count()
        for _ in range(max(0, 4 - count)):
            self.order(student, student, offering, "approved")

    def prepare_slots(self, teacher):
        today = timezone.now().astimezone(ZoneInfo("Asia/Muscat")).date()
        for days in (1, 2, 3):
            for hour in (16, 17, 18):
                starts = datetime.combine(today + timedelta(days=days), time(hour), tzinfo=ZoneInfo("Asia/Muscat"))
                # Withdrawing or booking a fixture manually is user progress.
                if AvailabilitySlot.objects.filter(teacher=teacher, starts_at=starts).exists():
                    continue
                ends = starts + timedelta(minutes=50)
                if not overlap(AvailabilitySlot.objects.filter(teacher=teacher, withdrawn_at__isnull=True), starts, ends).exists() and not participants_busy(teacher.pk, teacher.pk, starts, ends):
                    publish_slot(teacher, starts, 50)

    def free_slot(self, teacher, earliest, reuse=True):
        if reuse:
            slot = AvailabilitySlot.objects.filter(teacher=teacher, withdrawn_at__isnull=True, starts_at__gte=earliest).exclude(bookings__status="confirmed").order_by("starts_at").first()
            if slot:
                return slot
        starts = earliest.replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(96):
            ends = starts + timedelta(minutes=50)
            if not overlap(AvailabilitySlot.objects.filter(teacher=teacher, withdrawn_at__isnull=True), starts, ends).exists() and not participants_busy(teacher.pk, teacher.pk, starts, ends):
                return publish_slot(teacher, starts, 50)
            starts += timedelta(minutes=15)
        raise CommandError("No free demo slot was found. Existing lessons were preserved.")

    def write_guide(self, booking):
        base = "http://127.0.0.1:8765"
        labels = {"student": "Ученик", "teacher": "Преподаватель", "parent": "Родитель", "admin": "Администратор", "support": "Поддержка", "applicant": "Кандидат"}
        lines = ["# Ручной тест Dars", "", "Локальные учебные данные. Этот файл содержит пароли: не публиковать.", "", f"Вход: [{base}/login/]({base}/login/)", "", "| Роль | Email | Пароль |", "| --- | --- | --- |"]
        lines += [f"| {labels[key]} | {value['email']} | `{value['password']}` |" for key, value in self.data["accounts"].items()]
        lines += ["", "## Видеозвонок прямо сейчас", "", "1. В обычном окне браузера войти учеником. В другом браузере или приватном окне войти преподавателем. Две обычные вкладки одного профиля разделяют аккаунт и для этого не подходят.", f"2. В обоих окнах открыть [один и тот же видеокласс]({base}{self.data['urls']['classroom']}). Нажать **Join classroom** в каждом окне.", "3. Нажать **Turn microphone on** и **Turn camera on**, разрешить устройства браузеру. Они не включаются автоматически.", "4. Проверить имя второго участника, видео и звук, отключение/включение устройств, выход и повторный вход.", "5. На одном компьютере используйте наушники и только один активный микрофон, чтобы избежать эха. Некоторые камеры могут быть заняты первым браузером: это не обязательно ошибка приложения. Для полноценного разговора с двух устройств потребуется отдельная настройка HTTPS и сети.", f"6. Окно доступа заканчивается **{(booking.ends_at + timedelta(minutes=settings.CLASSROOM_LATE_MINUTES)).astimezone(ZoneInfo('Asia/Muscat')).strftime('%d.%m.%Y %H:%M')} по времени Омана (Asia/Muscat)**. После этого выполнить подготовку повторно.", "", "## Создать своё занятие через интерфейс", "", f"1. Преподаватель: [My schedule → Manage availability]({base}/schedule/availability/), добавить свободное время минимум через час, длительность **50 минут**. Часовой пояс профиля — Asia/Muscat; при необходимости изменить в профиле.", f"2. Ученик: [My lessons & purchases]({base}/purchases/), выбрать доступное купленное занятие **Mathematics foundations**, нажать **Book a time**, выбрать опубликованное время и подтвердить.", f"3. Проверить [расписание]({base}/schedule/) в обоих аккаунтах. Вход в созданный вручную видеокласс откроется за 10 минут до его начала. Готовая бронь выше перенесена в текущее окно только командой подготовки тестовых данных.", f"4. Для покупки с нуля: [каталог]({base}/catalog/) → **Manual demo teacher** → покупка → локальная имитация **Approved**. Реальные деньги и реквизиты карты не используются.", "5. Для отмены взять будущую бронь из расписания. Ранняя отмена учеником доступна минимум за 24 часа; позднее создаётся запрос. Преподаватель может отменить до начала. После планового окончания участники согласуют результат через Lesson result; спор рассматривает поддержка.", "", "## Другие роли и данные", "", f"- Родитель уже связан с демонстрационным учеником: подтверждение смоделировано только для этих тестовых аккаунтов. Может купить и забронировать занятие ему; в звонок не допускается.", f"- Администратор: [проверка анкет]({base}/teaching/review/), [каталог]({base}/catalog/manage/), [Django Admin]({base}/admin/). У этого локального аккаунта есть права суперпользователя.", "- Кандидат: заполненный черновик с образцом документа. Можно изменить анкету и отправить, затем проверить её администратором.", "- Поддержка: [очередь результатов и споров](http://127.0.0.1:8765/lessons/support/). Исправление окончательного решения доступно отдельному администратору.", "- Есть активный EN-договор преподавателя и AR-образец, две программы, оплаченные занятия, ошибочная/отменённая оплата, заказ для ручной оплаты, будущая бронь и свободные интервалы.", "- Файлы для загрузки: `demo-qualification.pdf`, `demo-signed-copy.pdf` рядом с этой инструкцией. Они явно помечены как искусственные образцы.", "- Видеокласс содержит совместную доску и аудиозапись после двух согласий. После планового окончания доступны результат, списание и начисление, затем отзыв. Подготовленные примеры: OUTCOMES.md, REVIEWS.md и CORRECTIONS.md в этой папке.", "", "## Подготовить снова", "", "В PowerShell из папки проекта:", "", "```powershell", ".\\.venv\\Scripts\\python.exe manage.py seed_manual_demo", ".\\scripts\\start-classroom.ps1", "```", "", "Команда сохраняет пароли, существующие брони и ваши решения; добавляет недостающие доступные занятия и новый текущий видеотест, когда предыдущий завершён. При изменении допуска преподавателя требуется сначала восстановить его обычным служебным сценарием. Сайт запускается через `scripts/start.ps1`, если не работает. Для знакомства со сценарием используйте готовый текущий видеокласс, а самостоятельное бронирование проверяйте отдельно.", ""]
        lines += ["## Проверить совместную доску", "", "После Join classroom доска ниже видео подключается автоматически. Нарисуйте штрих или добавьте текст: второй участник должен увидеть изменение. Undo my last item удаляет только ваш последний элемент. Преподавателю доступна Clear board с подтверждением. Обновите страницу и войдите в комнату снова: сохранённая доска восстановится. Во время потери связи редактирование недоступно; дождитесь статуса Board saved and connected. Звук записывается отдельной службой после согласия обоих участников. Доска и запись не подтверждают проведение урока.", ""]
        lines += ["## Проверить аудиозапись", "", "После подключения обоих участников каждый ставит флажок согласия и нажимает Allow audio recording. Одного согласия недостаточно. Дождитесь Audio recording is on, включите микрофоны и произнесите разные фразы. Любой участник может нажать Stop or decline recording. В Audio files появится файл для прослушивания и скачивания; доступ к нему есть только у ученика и преподавателя. Выход из звонка останавливает запись. Для новой попытки нужны новые согласия. Срок доступа — семь дней. В истории также подготовлен явно отмеченный искусственный пример с двумя тонами: он не является записью реального урока и не означает, что пользователь давал согласие на запись голоса.", ""]
        (self.folder / "START-HERE.md").write_text("\n".join(lines), encoding="utf-8")
        from django.core.management import call_command
        if settings.RECORDING_MODE == "local-sdk":
            call_command("seed_recording_sample", stdout=self.stdout)
