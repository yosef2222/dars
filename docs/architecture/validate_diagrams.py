"""Сверка UML с исходниками. Не заменяет синтаксический анализатор PlantUML."""
import argparse
import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from inspect_sources import ROOT, OUT, inspect


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate():
    source = inspect()
    models = source['models']
    witnesses = {(e['source'], e['target']) for e in source['dependencies'] if e['scope'] == 'runtime'}
    migrated = {op['name'].lower() for m in source['migrations'] for op in m['operations']
                if op['operation'] == 'CreateModel' and isinstance(op['name'], str)}
    # Восстанавливаем объявления полей из последовательности файлов миграций.
    # Это проверка согласованности исходников, не запрос django_migrations в БД.
    migrated_fields = {}
    for migration in sorted(source['migrations'], key=lambda m: m['path']):
        pkg = migration['path'].split('/')[0]
        tree = ast.parse((ROOT / migration['path']).read_text(encoding='utf-8-sig'))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or not isinstance(node.func.value, ast.Name) or node.func.value.id != 'migrations':
                continue
            kw = {k.arg: k.value for k in node.keywords}
            if node.func.attr == 'CreateModel':
                key = pkg + '.' + ast.literal_eval(kw['name']).lower()
                for pair in kw['fields'].elts:
                    migrated_fields[(key, ast.literal_eval(pair.elts[0]))] = pair.elts[1]
            elif node.func.attr in ('AddField', 'AlterField'):
                key = pkg + '.' + ast.literal_eval(kw['model_name']).lower()
                migrated_fields[(key, ast.literal_eval(kw['name']))] = kw['field']
    checked_migration_relations = 0
    for model, description in models.items():
        if description['abstract']:
            continue
        for name, field in description['fields'].items():
            if not field['target']:
                continue
            call = migrated_fields.get((model.lower(), name))
            require(call is not None, f'В миграциях нет поля {model}.{name}')
            require(call.func.attr == field['kind'], f'Миграция: другой вид связи {model}.{name}')
            kwargs = {k.arg: k.value for k in call.keywords}
            target = kwargs.get('to', call.args[0] if call.args else None)
            resolved = ('accounts.User' if target is not None and ast.unparse(target) == 'settings.AUTH_USER_MODEL' else
                        target.value if isinstance(target, ast.Constant) else None)
            require(resolved is not None and resolved.lower() == field['target'].lower(), f'Миграция: другая цель {model}.{name}')
            nullable = isinstance(kwargs.get('null'), ast.Constant) and kwargs['null'].value is True
            require(nullable == field['null'], f'Миграция: другая обязательность {model}.{name}')
            checked_migration_relations += 1
    diagrams = []
    for file in sorted(OUT.glob('*.puml')):
        text = file.read_text(encoding='utf-8')
        require(text.count('@startuml') == 1 and text.count('@enduml') == 1, f'{file.name}: границы диаграммы')
        require(not re.search(r'^\s*!include', text, re.M), f'{file.name}: внешние include не разрешены этой проверкой')
        active = [s for s in text.splitlines() if not s.lstrip().startswith("'")]
        require(sum(s.count('{') for s in active) == sum(s.count('}') for s in active), f'{file.name}: скобки')
        declarations = re.findall(r'\b(?:class|enum|package|component|interface|database|queue|artifact)\s+"[^"\n]*"\s+as\s+(\w+)', text)
        require(len(declarations) == len(set(declarations)), f'{file.name}: повторный идентификатор')
        mapped = dict(re.findall(r"^' @model (\w+) ([\w.]+)$", text, re.M))
        for alias, model in mapped.items():
            require(model in models, f'{file.name}: модель {model} отсутствует')
            require(alias in declarations, f'{file.name}: класс {alias} не объявлен')
            require(model.split('.')[-1].lower() in migrated, f'{file.name}: нет CreateModel для {model}')
        for alias, field in re.findall(r"^' @field (\w+) (\w+)$", text, re.M):
            require(alias in mapped, f'{file.name}: неизвестный класс {alias}')
            model = models[mapped[alias]]
            require(field in {**model.get('inherited_fields', {}), **model['fields']}, f'{file.name}: поле {alias}.{field} отсутствует')
        relations = re.findall(r"^' @relation ([\w.]+) (\w+)\n([^\n]+)$", text, re.M)
        for child, name, line in relations:
            require(child in models and name in models[child]['fields'], f'{file.name}: неверное поле связи {child}.{name}')
            field = models[child]['fields'][name]
            require(field['target'], f'{file.name}: {child}.{name} не отношение')
            parent = field['target']
            left = '0..*' if field['kind'] == 'ManyToManyField' else '0..1' if field['null'] else '1'
            right = '0..1' if field['kind'] == 'OneToOneField' else '0..*'
            expected = f'{parent.replace(".", "_")} "{left}" -- "{right}" {child.replace(".", "_")} : '
            require(line.startswith(expected), f'{file.name}: кратность/направление {child}.{name}: {line}')
            require(parent in mapped.values() and child in mapped.values(), f'{file.name}: конец связи не объявлен')
        assoc = re.findall(r'^\w+ "[0-9.*]+" -- "[0-9.*]+" \w+ : ', text, re.M)
        require(len(assoc) == len(relations), f'{file.name}: ассоциация без свидетельства')
        deps = re.findall(r"^' @dependency (\w+) (\w+)$", text, re.M)
        for a, b in deps:
            require((a, b) in witnesses, f'{file.name}: зависимость {a} -> {b} не найдена')
        for pkg in re.findall(r"^' @package (\w+)$", text, re.M):
            require((ROOT / pkg / '__init__.py').is_file(), f'{file.name}: нет пакета {pkg}')
        diagrams.append(dict(file=file.name, models=len(mapped), fields=len(re.findall(r"^' @field ", text, re.M)),
                             relations=len(relations), dependencies=len(deps),
                             sha256=hashlib.sha256(file.read_bytes()).hexdigest()))

    # Точки интеграций проверяются по настоящим определениям и вызовам, не по README.
    calls = {
        'config/asgi.py': ['ProtocolTypeRouter', 'AuthMiddlewareStack', 'OriginValidator'],
        'classroom/provider.py': ['LiveKitAPI', 'AccessToken', 'create_room', 'delete_room'],
        'whiteboard/consumers.py': ['group_add', 'group_send', 'database_sync_to_async'],
        'recordings/capture.py': ['AudioStream', 'Room', 'writeframesraw', 'store_wav'],
        'recordings/management/commands/run_recording_worker.py': ['claim_next', 'capture_recording', 'sweep'],
        'classroom/management/commands/run_classroom_worker.py': ['reconcile_classrooms'],
        'lessons/presence.py': ['WebhookReceiver', 'TokenVerifier'],
        'payments/providers.py': ['require_demo', 'verify_notification'],
        'payments/services.py': ['receive_notification', 'get_or_create'],
        'core/storage.py': ['PrivateStorage'],
    }
    for path, names in calls.items():
        tree = ast.parse((ROOT / path).read_text(encoding='utf-8-sig'))
        actual = {n.name for n in ast.walk(tree) if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))}
        actual |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        actual |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        for name in names:
            require(name in actual, f'Не найдена точка интеграции {path}: {name}')
    for script in (OUT / 'inspect_sources.py', OUT / 'validate_diagrams.py'):
        compile(script.read_text(encoding='utf-8'), str(script), 'exec')
    for name in ('component_diagram.puml', 'package_diagram.puml', 'domain_model.puml', 'README.md'):
        require((OUT / name).is_file(), f'Не найден обязательный файл {name}')

    report = dict(date='2026-10-22', status='passed',
                  claim_boundary='Только статическая сверка с кодом и структурные проверки; не компиляция PlantUML, не запуск приложения',
                  python_files=len(source['files']), model_classes=len(models),
                  migration_python_files=len(source['migrations']),
                  migration_operation_count=sum(len(m['operations']) for m in source['migrations']),
                  checked_migration_relations=checked_migration_relations,
                  diagrams=diagrams, integration_evidence_files=len(calls),
                  plantuml=dict(status='not_run', reason='PlantUML CLI/JAR не найден; установка и внешний рендеринг не выполнялись'),
                  svg_generated=False)
    return report


def render(report, jar):
    jar = Path(jar).resolve()
    require(jar.is_file(), 'Указанный локальный PlantUML JAR не найден')
    java = shutil.which('java')
    require(java, 'Java не найден')
    files = sorted(OUT.glob('*.puml'))
    command = [java, '-jar', str(jar), '-charset', 'UTF-8', '-tsvg', *map(str, files)]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=120, encoding='utf-8', errors='replace')
    report['plantuml'] = dict(status='passed' if result.returncode == 0 else 'failed', exit_code=result.returncode,
                              stdout=result.stdout, stderr=result.stderr)
    report['svg_generated'] = result.returncode == 0 and all(f.with_suffix('.svg').is_file() for f in files)
    require(report['svg_generated'], 'PlantUML не смог создать все SVG; смотрите вывод renderer')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plantuml-jar', help='Путь к уже существующему локальному JAR; без скачивания и установки')
    args = parser.parse_args()
    report = validate()
    if args.plantuml_jar:
        render(report, args.plantuml_jar)
    (OUT / 'validation.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(dict(status=report['status'], diagrams=len(report['diagrams']),
                         models=sum(d['models'] for d in report['diagrams']),
                         associations=sum(d['relations'] for d in report['diagrams']),
                         package_dependencies=sum(d['dependencies'] for d in report['diagrams']),
                         plantuml=report['plantuml']['status']), ensure_ascii=False))
