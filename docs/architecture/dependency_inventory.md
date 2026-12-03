# Инвентаризация зависимостей пакетов

Дата статического анализа: 22.10.2026. Стрелка направлена от использующего пакета к используемому.
Межпакетные абсолютные импорты, включая отложенные внутри функций, строковые ссылки моделей и include маршрутов. Внутрипакетные относительные импорты не образуют ребра между пакетами.
`AUTH_USER_MODEL` разрешён как `accounts.User` по config/settings.py. Это не граф выполнения вызовов.

Зависимости настроек через django.conf.settings, подключение INSTALLED_APPS и косвенные ORM-пути не сводятся к Python-import. Последние объяснены в README. Рендеринг шаблонов и загрузка JS — связи компонентов, а не Python-пакетов.

## Рабочий код

| Зависимость | Свидетельства |
|---|---|
| `catalog` → `accounts` | catalog/forms.py:7 (import); catalog/models.py:45 (model_reference); catalog/services.py:7 (import) |
| `catalog` → `contracts` | catalog/forms.py:8 (import); catalog/services.py:8 (import); catalog/services.py:9 (import) |
| `catalog` → `core` | catalog/admin.py:3 (import); catalog/services.py:10 (import); catalog/services.py:11 (import); catalog/views.py:7 (import) |
| `catalog` → `reviews` | catalog/views.py:8 (import) |
| `classroom` → `accounts` | classroom/models.py:23 (model_reference); classroom/services.py:10 (import) |
| `classroom` → `core` | classroom/admin.py:3 (import); classroom/provider.py:11 (import); classroom/services.py:11 (import) |
| `classroom` → `recordings` | classroom/urls.py:7 (url_include); classroom/views.py:35 (import) |
| `classroom` → `scheduling` | classroom/models.py:9 (model_reference); classroom/services.py:12 (import); classroom/views.py:10 (import) |
| `config` → `accounts` | config/urls.py:8 (url_include) |
| `config` → `catalog` | config/urls.py:11 (url_include) |
| `config` → `classroom` | config/urls.py:14 (url_include) |
| `config` → `contracts` | config/urls.py:10 (url_include) |
| `config` → `core` | config/backup_preview.py:3 (import); config/deployment.py:3 (import); config/urls.py:3 (import) |
| `config` → `lessons` | config/urls.py:15 (url_include) |
| `config` → `payments` | config/urls.py:12 (url_include) |
| `config` → `reviews` | config/urls.py:16 (url_include) |
| `config` → `scheduling` | config/urls.py:13 (url_include) |
| `config` → `teachers` | config/urls.py:9 (url_include) |
| `config` → `whiteboard` | config/asgi.py:11 (import) |
| `contracts` → `accounts` | contracts/models.py:51 (model_reference); contracts/models.py:66 (model_reference); contracts/services.py:12 (import); contracts/views.py:8 (import) |
| `contracts` → `core` | contracts/admin.py:3 (import); contracts/forms.py:8 (import); contracts/forms.py:9 (import); contracts/models.py:8 (import); contracts/services.py:13 (import); contracts/services.py:14 (import); contracts/services.py:15 (import); contracts/views.py:9 (import) |
| `contracts` → `teachers` | contracts/models.py:52 (model_reference); contracts/services.py:16 (import); contracts/views.py:10 (import) |
| `core` → `accounts` | core/audit.py:1 (import); core/http.py:4 (import) |
| `lessons` → `accounts` | lessons/corrections.py:9 (import); lessons/corrections.py:10 (import); lessons/models.py:25 (model_reference); lessons/models.py:31 (model_reference); lessons/models.py:43 (model_reference); lessons/models.py:70 (model_reference); lessons/models.py:91 (model_reference); lessons/models.py:104 (model_reference); lessons/services.py:7 (import); lessons/services.py:8 (import); lessons/views.py:15 (import) |
| `lessons` → `classroom` | lessons/presence.py:11 (import); lessons/presence.py:12 (import); lessons/services.py:9 (import) |
| `lessons` → `core` | lessons/corrections.py:11 (import); lessons/services.py:10 (import) |
| `lessons` → `payments` | lessons/corrections.py:12 (import); lessons/corrections.py:13 (import); lessons/services.py:11 (import); lessons/services.py:12 (import); lessons/services.py:13 (import) |
| `lessons` → `scheduling` | lessons/corrections.py:14 (import); lessons/corrections.py:15 (import); lessons/models.py:19 (model_reference); lessons/models.py:42 (model_reference); lessons/models.py:103 (model_reference); lessons/services.py:14 (import); lessons/services.py:15 (import); lessons/views.py:16 (import); lessons/views.py:17 (import) |
| `payments` → `accounts` | payments/forms.py:4 (import); payments/models.py:17 (model_reference); payments/models.py:18 (model_reference); payments/models.py:20 (model_reference); payments/services.py:10 (import) |
| `payments` → `catalog` | payments/models.py:19 (model_reference); payments/models.py:21 (model_reference); payments/services.py:11 (import); payments/services.py:12 (import); payments/views.py:13 (import) |
| `payments` → `contracts` | payments/services.py:13 (import) |
| `payments` → `core` | payments/admin.py:3 (import); payments/services.py:14 (import) |
| `payments` → `scheduling` | payments/views.py:18 (import) |
| `recordings` → `accounts` | recordings/models.py:41 (model_reference) |
| `recordings` → `classroom` | recordings/capture.py:18 (import); recordings/services.py:13 (import); recordings/services.py:14 (import); recordings/services.py:15 (import); recordings/views.py:14 (import) |
| `recordings` → `core` | recordings/capture.py:19 (import); recordings/models.py:6 (import); recordings/services.py:16 (import); recordings/services.py:17 (import) |
| `recordings` → `scheduling` | recordings/models.py:14 (model_reference); recordings/services.py:18 (import); recordings/services.py:154 (import); recordings/views.py:15 (import) |
| `reviews` → `accounts` | reviews/models.py:17 (model_reference); reviews/models.py:18 (model_reference); reviews/models.py:37 (model_reference); reviews/models.py:51 (model_reference); reviews/models.py:55 (model_reference); reviews/services.py:11 (import); reviews/views.py:11 (import) |
| `reviews` → `core` | reviews/services.py:12 (import); reviews/services.py:13 (import); reviews/views.py:12 (import) |
| `reviews` → `lessons` | reviews/services.py:14 (import); reviews/views.py:13 (import) |
| `reviews` → `payments` | reviews/services.py:15 (import) |
| `reviews` → `scheduling` | reviews/models.py:16 (model_reference); reviews/services.py:16 (import); reviews/services.py:17 (import); reviews/views.py:14 (import); reviews/views.py:15 (import) |
| `scheduling` → `accounts` | scheduling/models.py:21 (model_reference); scheduling/models.py:54 (model_reference); scheduling/models.py:55 (model_reference); scheduling/models.py:56 (model_reference); scheduling/models.py:67 (model_reference); scheduling/models.py:70 (model_reference); scheduling/models.py:88 (model_reference); scheduling/services.py:11 (import) |
| `scheduling` → `classroom` | scheduling/services.py:218 (import) |
| `scheduling` → `contracts` | scheduling/models.py:60 (model_reference); scheduling/services.py:12 (import) |
| `scheduling` → `core` | scheduling/admin.py:3 (import); scheduling/services.py:13 (import) |
| `scheduling` → `payments` | scheduling/models.py:53 (model_reference); scheduling/services.py:14 (import); scheduling/services.py:15 (import); scheduling/services.py:16 (import) |
| `teachers` → `accounts` | teachers/models.py:20 (model_reference); teachers/models.py:72 (model_reference); teachers/services.py:6 (import); teachers/views.py:8 (import) |
| `teachers` → `catalog` | teachers/forms.py:4 (import); teachers/models.py:26 (model_reference) |
| `teachers` → `contracts` | teachers/views.py:9 (import) |
| `teachers` → `core` | teachers/admin.py:3 (import); teachers/forms.py:5 (import); teachers/models.py:7 (import); teachers/services.py:7 (import); teachers/services.py:8 (import); teachers/views.py:10 (import) |
| `whiteboard` → `accounts` | whiteboard/models.py:15 (model_reference) |
| `whiteboard` → `classroom` | whiteboard/services.py:8 (import); whiteboard/services.py:9 (import) |
| `whiteboard` → `core` | whiteboard/services.py:10 (import) |
| `whiteboard` → `scheduling` | whiteboard/consumers.py:16 (import); whiteboard/models.py:6 (model_reference) |

## Лабораторные помощники

| Зависимость | Свидетельства |
|---|---|
| `classroom` → `scheduling` | classroom/transport_checks.py:16 (import); classroom/transport_checks.py:17 (import); classroom/transport_checks.py:18 (import) |
| `core` → `accounts` | core/performance.py:55 (import) |
| `core` → `catalog` | core/performance.py:56 (import); core/performance.py:57 (import) |
| `core` → `classroom` | core/performance.py:58 (import); core/performance.py:59 (import) |
| `core` → `config` | core/performance.py:17 (import) |
| `core` → `contracts` | core/performance.py:60 (import); core/performance.py:61 (import) |
| `core` → `payments` | core/performance.py:65 (import); core/performance.py:66 (import) |
| `core` → `scheduling` | core/performance.py:67 (import); core/performance.py:68 (import) |
| `core` → `teachers` | core/performance.py:69 (import); core/performance.py:70 (import) |
| `recordings` → `classroom` | recordings/transport_checks.py:16 (import); recordings/transport_checks.py:17 (import) |

## Management-команды

| Зависимость | Свидетельства |
|---|---|
| `accounts` → `core` | accounts/management/commands/backup_project.py:2 (import); accounts/management/commands/measure_performance.py:8 (import); accounts/management/commands/preview_project_backup.py:7 (import); accounts/management/commands/preview_project_backup.py:8 (import); accounts/management/commands/verify_project_backup.py:2 (import) |
| `classroom` → `accounts` | classroom/management/commands/seed_classroom_demo.py:11 (import); classroom/management/commands/seed_manual_demo.py:21 (import); classroom/management/commands/seed_manual_demo.py:22 (import) |
| `classroom` → `catalog` | classroom/management/commands/seed_classroom_demo.py:12 (import); classroom/management/commands/seed_manual_demo.py:23 (import); classroom/management/commands/seed_manual_demo.py:24 (import) |
| `classroom` → `contracts` | classroom/management/commands/seed_manual_demo.py:26 (import); classroom/management/commands/seed_manual_demo.py:27 (import) |
| `classroom` → `core` | classroom/management/commands/seed_classroom_demo.py:14 (import); classroom/management/commands/seed_manual_demo.py:28 (import); classroom/management/commands/seed_manual_demo.py:29 (import); classroom/management/commands/seed_manual_demo.py:30 (import) |
| `classroom` → `payments` | classroom/management/commands/seed_classroom_demo.py:15 (import); classroom/management/commands/seed_manual_demo.py:31 (import); classroom/management/commands/seed_manual_demo.py:32 (import) |
| `classroom` → `scheduling` | classroom/management/commands/publish_classroom_demo.py:14 (import); classroom/management/commands/seed_classroom_demo.py:16 (import); classroom/management/commands/seed_classroom_demo.py:17 (import); classroom/management/commands/seed_manual_demo.py:33 (import); classroom/management/commands/seed_manual_demo.py:34 (import) |
| `classroom` → `teachers` | classroom/management/commands/seed_manual_demo.py:35 (import); classroom/management/commands/seed_manual_demo.py:36 (import) |
| `lessons` → `accounts` | lessons/management/commands/seed_outcome_demo.py:12 (import) |
| `lessons` → `catalog` | lessons/management/commands/seed_outcome_demo.py:13 (import) |
| `lessons` → `classroom` | lessons/management/commands/seed_correction_demo.py:5 (import); lessons/management/commands/seed_outcome_demo.py:14 (import) |
| `lessons` → `core` | lessons/management/commands/seed_outcome_demo.py:15 (import) |
| `lessons` → `payments` | lessons/management/commands/seed_outcome_demo.py:16 (import); lessons/management/commands/seed_outcome_demo.py:17 (import); lessons/management/commands/seed_outcome_demo.py:18 (import) |
| `lessons` → `scheduling` | lessons/management/commands/seed_outcome_demo.py:19 (import); lessons/management/commands/seed_outcome_demo.py:20 (import) |
| `payments` → `accounts` | payments/management/commands/seed_purchase_demo.py:10 (import) |
| `recordings` → `classroom` | recordings/management/commands/seed_recording_sample.py:30 (import) |
| `recordings` → `core` | recordings/management/commands/seed_recording_sample.py:17 (import) |
| `recordings` → `scheduling` | recordings/management/commands/seed_recording_sample.py:20 (import) |
| `reviews` → `accounts` | reviews/management/commands/seed_review_demo.py:13 (import) |
| `reviews` → `catalog` | reviews/management/commands/seed_review_demo.py:14 (import) |
| `reviews` → `classroom` | reviews/management/commands/seed_review_demo.py:15 (import) |
| `reviews` → `core` | reviews/management/commands/seed_review_demo.py:16 (import) |
| `reviews` → `lessons` | reviews/management/commands/seed_review_demo.py:17 (import) |
| `reviews` → `payments` | reviews/management/commands/seed_review_demo.py:18 (import); reviews/management/commands/seed_review_demo.py:19 (import); reviews/management/commands/seed_review_demo.py:20 (import) |
| `reviews` → `scheduling` | reviews/management/commands/seed_review_demo.py:21 (import); reviews/management/commands/seed_review_demo.py:22 (import) |
| `scheduling` → `accounts` | scheduling/management/commands/seed_schedule_demo.py:9 (import) |
| `teachers` → `accounts` | teachers/management/commands/seed_teacher_demo.py:14 (import) |
| `teachers` → `catalog` | teachers/management/commands/seed_teacher_demo.py:15 (import); teachers/management/commands/seed_teacher_demo.py:16 (import) |
| `teachers` → `contracts` | teachers/management/commands/seed_teacher_demo.py:17 (import); teachers/management/commands/seed_teacher_demo.py:18 (import) |
| `teachers` → `core` | teachers/management/commands/seed_teacher_demo.py:19 (import); teachers/management/commands/seed_teacher_demo.py:20 (import) |

## Миграции

| Зависимость | Свидетельства |
|---|---|
| `contracts` → `core` | contracts/migrations/0001_initial.py:3 (import) |
| `recordings` → `core` | recordings/migrations/0001_initial.py:3 (import) |
| `teachers` → `core` | teachers/migrations/0001_initial.py:3 (import) |

## Тесты

| Зависимость | Свидетельства |
|---|---|
| `catalog` → `contracts` | catalog/tests.py:8 (import); catalog/tests.py:9 (import) |
| `catalog` → `core` | catalog/tests.py:10 (import) |
| `catalog` → `teachers` | catalog/tests.py:11 (import) |
| `classroom` → `accounts` | classroom/test_manual_seed.py:14 (import); classroom/tests.py:15 (import) |
| `classroom` → `contracts` | classroom/tests.py:16 (import) |
| `classroom` → `core` | classroom/test_remote.py:7 (import); classroom/test_remote.py:8 (import) |
| `classroom` → `payments` | classroom/test_manual_seed.py:15 (import); classroom/test_remote.py:11 (import) |
| `classroom` → `recordings` | classroom/test_remote.py:9 (import) |
| `classroom` → `scheduling` | classroom/test_manual_seed.py:16 (import); classroom/test_manual_seed.py:17 (import); classroom/test_remote.py:10 (import); classroom/tests.py:17 (import); classroom/tests.py:18 (import); classroom/tests.py:19 (import) |
| `contracts` → `core` | contracts/tests.py:13 (import) |
| `contracts` → `teachers` | contracts/tests.py:14 (import); contracts/tests.py:15 (import) |
| `core` → `classroom` | core/test_deployment.py:83 (import) |
| `core` → `whiteboard` | core/test_performance.py:96 (import); core/test_performance.py:104 (import) |
| `lessons` → `accounts` | lessons/test_corrections.py:15 (import); lessons/tests.py:17 (import); lessons/tests.py:117 (import) |
| `lessons` → `catalog` | lessons/test_corrections.py:16 (import) |
| `lessons` → `classroom` | lessons/test_corrections.py:17 (import); lessons/tests.py:19 (import); lessons/tests.py:20 (import); lessons/tests.py:21 (import) |
| `lessons` → `payments` | lessons/test_corrections.py:18 (import); lessons/tests.py:22 (import) |
| `lessons` → `reviews` | lessons/test_corrections.py:19 (import) |
| `lessons` → `scheduling` | lessons/test_corrections.py:20 (import); lessons/test_corrections.py:220 (import); lessons/tests.py:23 (import); lessons/tests.py:24 (import); lessons/tests.py:101 (import) |
| `payments` → `accounts` | payments/tests.py:15 (import) |
| `payments` → `catalog` | payments/tests.py:16 (import); payments/tests.py:17 (import) |
| `payments` → `contracts` | payments/tests.py:18 (import) |
| `payments` → `teachers` | payments/tests.py:19 (import) |
| `recordings` → `accounts` | recordings/tests.py:24 (import) |
| `recordings` → `classroom` | recordings/test_remote.py:4 (import); recordings/test_remote.py:5 (import); recordings/tests.py:25 (import); recordings/tests.py:26 (import) |
| `recordings` → `core` | recordings/test_remote.py:6 (import) |
| `recordings` → `payments` | recordings/test_remote.py:7 (import) |
| `recordings` → `scheduling` | recordings/test_remote.py:8 (import); recordings/tests.py:27 (import) |
| `reviews` → `accounts` | reviews/tests.py:14 (import); reviews/tests.py:81 (import); reviews/tests.py:300 (import) |
| `reviews` → `catalog` | reviews/tests.py:15 (import); reviews/tests.py:16 (import) |
| `reviews` → `classroom` | reviews/test_journey.py:16 (import); reviews/test_journey.py:17 (import); reviews/tests.py:17 (import) |
| `reviews` → `lessons` | reviews/test_journey.py:18 (import); reviews/test_journey.py:19 (import); reviews/tests.py:18 (import); reviews/tests.py:19 (import); reviews/tests.py:301 (import) |
| `reviews` → `payments` | reviews/test_journey.py:20 (import); reviews/tests.py:93 (import); reviews/tests.py:302 (import) |
| `reviews` → `recordings` | reviews/test_journey.py:21 (import) |
| `reviews` → `scheduling` | reviews/test_journey.py:22 (import); reviews/tests.py:20 (import); reviews/tests.py:21 (import); reviews/tests.py:87 (import); reviews/tests.py:303 (import) |
| `reviews` → `whiteboard` | reviews/test_journey.py:23 (import) |
| `scheduling` → `accounts` | scheduling/tests.py:15 (import) |
| `scheduling` → `catalog` | scheduling/tests.py:16 (import) |
| `scheduling` → `contracts` | scheduling/tests.py:17 (import); scheduling/tests.py:18 (import) |
| `scheduling` → `payments` | scheduling/tests.py:19 (import); scheduling/tests.py:20 (import); scheduling/tests.py:21 (import) |
| `scheduling` → `teachers` | scheduling/tests.py:22 (import) |
| `teachers` → `accounts` | teachers/testing.py:11 (import) |
| `teachers` → `catalog` | teachers/testing.py:12 (import); teachers/tests.py:152 (import) |
| `teachers` → `contracts` | teachers/testing.py:13 (import); teachers/testing.py:14 (import); teachers/tests.py:153 (import) |
| `teachers` → `core` | teachers/testing.py:15 (import); teachers/testing.py:16 (import); teachers/tests.py:10 (import); teachers/tests.py:154 (import) |
| `whiteboard` → `accounts` | whiteboard/tests.py:19 (import) |
| `whiteboard` → `classroom` | whiteboard/tests.py:20 (import); whiteboard/tests.py:21 (import) |
| `whiteboard` → `config` | whiteboard/tests.py:179 (import) |
| `whiteboard` → `scheduling` | whiteboard/tests.py:22 (import); whiteboard/tests.py:23 (import) |

## Взаимные зависимости

В рабочем контуре прямо встречаются пары `teachers ↔ contracts`, `payments ↔ scheduling`, `scheduling ↔ classroom`, `classroom ↔ recordings`. Дополнительно есть цикл `catalog → reviews → payments → catalog`.
Отложенный импорт `classroom.services.schedule_close` в `scheduling/services.py` не устраняет зависимость пакетов. Наличие цикла в агрегированном графе не доказывает ошибку импорта Python.
Лабораторный `core.performance` зависит от `config`, `accounts`, `catalog`, `classroom`, `contracts`, `payments`, `scheduling`, `teachers`. Поэтому пакет `core` в целом нельзя считать независимым от прикладной части.

## Границы статической проверки

Список не является универсальным анализом всех динамических импортов. `import_module(settings.SESSION_ENGINE)` в BoardConsumer обращается к выбранному Django session backend; конкретное значение из секретного окружения не читалось. Миграционные зависимости исследованы отдельно в source_inventory.json. Применение миграций к текущей БД не проверялось.
