"""Повторяемый статический сбор свидетельств: без Django setup, БД и .env."""
import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent
PACKAGES = 'accounts catalog teachers contracts payments scheduling classroom whiteboard recordings lessons reviews core config'.split()
RELATIONS = ('ForeignKey', 'OneToOneField', 'ManyToManyField')


def inspect():
    models, edges, files, migrations = {}, [], [], []
    for pkg in PACKAGES:
        for file in sorted((ROOT / pkg).rglob('*.py')):
            raw = file.read_text(encoding='utf-8-sig')
            tree = ast.parse(raw)
            rel = file.relative_to(ROOT).as_posix()
            scope = ('test' if 'tests' in file.parts or file.name.startswith('test') else
                     'migration' if 'migrations' in file.parts else
                     'command' if 'management' in file.parts else
                     'laboratory' if file.name in ('performance.py', 'transport_checks.py') else 'runtime')
            files.append({'path': rel, 'scope': scope, 'lines': len(raw.splitlines())})
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [x.name for x in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    modules = [node.module or '']
                for module in modules:
                    dep = module.split('.')[0]
                    if dep in PACKAGES and dep != pkg:
                        edges.append(dict(source=pkg, target=dep, path=rel, line=node.lineno,
                                          kind='import', scope=scope, module=module))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'include' and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        dep = arg.value.split('.')[0]
                        if dep in PACKAGES and dep != pkg:
                            edges.append(dict(source=pkg, target=dep, path=rel, line=node.lineno,
                                              kind='url_include', scope=scope, module=arg.value))
            if scope == 'migration':
                operations = []
                dependencies = []
                for item in ast.walk(tree):
                    if isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'dependencies' for t in item.targets):
                        dependencies = [ast.unparse(v) for v in item.value.elts] if isinstance(item.value, (ast.List, ast.Tuple)) else [ast.unparse(item.value)]
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == 'migrations':
                        operations.append({'operation': node.func.attr, 'line': node.lineno,
                                           'name': next((k.value.value for k in node.keywords if k.arg in ('name', 'model_name') and isinstance(k.value, ast.Constant)), None)})
                migrations.append({'path': rel, 'dependencies': dependencies, 'operations': operations})
            if file.name != 'models.py':
                continue
            for cls in tree.body:
                if not isinstance(cls, ast.ClassDef):
                    continue
                fields, abstract = {}, False
                bases = [ast.unparse(b) for b in cls.bases]
                if not any(b in ('models.Model', 'AbstractUser', 'BilingualName', 'CorrectionRecord') for b in bases):
                    continue
                for node in cls.body:
                    if isinstance(node, ast.ClassDef) and node.name == 'Meta':
                        abstract = any(isinstance(x, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'abstract' for t in x.targets) and isinstance(x.value, ast.Constant) and x.value.value is True for x in node.body)
                    if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call) or not isinstance(node.value.func, ast.Attribute):
                        continue
                    kind = node.value.func.attr
                    if not kind.endswith('Field') and kind not in RELATIONS:
                        continue
                    name = node.targets[0].id
                    kwargs = {k.arg: ast.unparse(k.value) for k in node.value.keywords}
                    target = None
                    if kind in RELATIONS:
                        arg = node.value.args[0] if node.value.args else next(k.value for k in node.value.keywords if k.arg == 'to')
                        if isinstance(arg, ast.Constant):
                            target = arg.value if '.' in arg.value else pkg + '.' + arg.value
                        elif ast.unparse(arg) == 'settings.AUTH_USER_MODEL':
                            target = 'accounts.User'
                        elif isinstance(arg, ast.Name):
                            target = pkg + '.' + arg.id
                        if target and target.split('.')[0] != pkg:
                            edges.append(dict(source=pkg, target=target.split('.')[0], path=rel, line=node.lineno,
                                              kind='model_reference', scope=scope, module=target))
                    fields[name] = dict(kind=kind, line=node.lineno, target=target, null=kwargs.get('null') == 'True', kwargs=kwargs)
                models[pkg + '.' + cls.name] = dict(path=rel, line=cls.lineno, abstract=abstract, fields=fields, bases=bases)
    for name in ('catalog.Subject', 'catalog.Program'):
        models[name]['inherited_fields'] = models['catalog.BilingualName']['fields']
    return dict(date='2026-10-22', scope='Статический анализ кода; не проверка работающих сервисов и применённой схемы БД',
                packages=PACKAGES, files=files, dependencies=edges, models=models, migrations=migrations)


if __name__ == '__main__':
    result = inspect()
    (OUT / 'source_inventory.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'python_files': len(result['files']), 'models': len(result['models']),
                      'migration_files': len(result['migrations']),
                      'relations': sum(bool(v['target']) for m in result['models'].values() for v in m['fields'].values())}))
