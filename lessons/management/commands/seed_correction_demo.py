import json
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.urls import reverse
from classroom.management.commands import seed_manual_demo


class Command(BaseCommand):
    help = "Add new, clearly marked manual correction fixtures without changing existing decisions."

    def handle(self, *args, **options):
        call_command("seed_outcome_demo", corrections=True, stdout=self.stdout)
        data = json.loads((seed_manual_demo.demo_folder() / "data.json").read_text(encoding="utf-8"))
        lines = ["# Исправления результатов: ручная проверка", "", "Все суммы и решения относятся к новым синтетическим примерам.",
            "Аккаунты и пароли сохранены в START-HERE.md. Повторный посев сохраняет ваши изменения.", "",
            "Войдите как admin. В correction_ready откройте Correct this decision, выберите техническую отмену, объясните причину и нажмите Preview correction.",
            "Проверьте -7.125 OMR и возврат занятия; отметьте подтверждение и нажмите Confirm correction.",
            "Войдите как teacher и сравните первоначальное начисление с корректировкой и итоговым балансом.",
            "correction_reversed уже содержит пример отмены начисления, correction_restored — отмены и последующего восстановления.",
            "correction_browser выделен для браузерной проверки; его история также сохраняется при повторе.", ""]
        for key, value in data["outcomes"].items():
            if key.startswith("correction_"):
                lines.append(f"- {key}: http://127.0.0.1:8765{value['url']}")
                lines.append("  Исправление: http://127.0.0.1:8765" + reverse("correct_lesson_result", args=[value["booking_id"]]))
        lines += ["", "История завершённых уроков: http://127.0.0.1:8765/lessons/support/?view=settled", "",
            "Поддержка, ученик и преподаватель не могут применять исправления. Банковских выплат эти действия не выполняют."]
        (seed_manual_demo.demo_folder() / "CORRECTIONS.md").write_text("\n".join(lines), encoding="utf-8")
        self.stdout.write("Correction fixtures ready: .local/manual-test/CORRECTIONS.md")
