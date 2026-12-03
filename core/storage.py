from uuid import uuid4

from django.core.files.storage import Storage, storages


class PrivateStorage(Storage):
    """Delegate at use time so test/deployment storage overrides remain effective."""
    def _open(self, name, mode="rb"):
        return storages["private"].open(name, mode)

    def _save(self, name, content):
        return storages["private"].save(name, content)

    def exists(self, name):
        return storages["private"].exists(name)

    def delete(self, name):
        return storages["private"].delete(name)

    def size(self, name):
        return storages["private"].size(name)

    def url(self, name):
        raise ValueError("Private files require an authorized download view.")


def private_storage():
    return PrivateStorage()


def private_path(instance, filename):
    suffix = filename.rsplit(".", 1)[-1].lower()
    return f"{instance._meta.app_label}/{uuid4().hex}.{suffix}"
