"""Immutable model registrations and explicitly managed, atomically pinned aliases."""
from pathlib import Path
from . import schemas
from .adapters.brainco import inspect_bundle
from .errors import Code, require
from .io import atomic_json, locked, now, read_json


class Registry:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def _path(self, kind, name):
        schemas.identifier(name)
        require(kind in {"checkpoints", "runtimes", "sites"}, "Unknown registry kind")
        return self.root / "configs" / kind / f"{name}.json"

    def get(self, kind, name):
        value = read_json(self._path(kind, name))
        validator = {"checkpoints": schemas.checkpoint, "runtimes": schemas.runtime, "sites": schemas.site}[kind]
        validator(value)
        require(value["id"] == name, "Registration filename/ID mismatch", Code.INTEGRITY)
        return value

    def list(self):
        directory = self.root / "configs" / "checkpoints"
        return [self.get("checkpoints", p.stem) for p in sorted(directory.glob("*.json"))]

    def register(self, bundle, name, identity):
        schemas.identifier(name)
        schemas.identity(identity)
        info = inspect_bundle(bundle, scope="full")
        manifest, config = info["manifest"], info["assets"]["resolved_config"]
        record = {"schema": "wla.deploy.checkpoint.v1", "id": name, "identity": identity,
                  "bundle_id": info["bundle_id"], "training_source": manifest["training_source"],
                  "exporter_source": manifest["adapter_source"], "backbone_revision": manifest["backbone_revision"],
                  "dataset_revision": config["source_revision"], "split_hash": config["split_hash"],
                  "statistics_hash": config["statistics_hash"], "files": manifest["files"], "registered_at": now()}
        schemas.checkpoint(record)
        with locked(self.root / "configs" / ".registry.lock"):
            aliases = self.aliases()
            require(name not in aliases, "Registration ID already used as alias")
            if "predecessor" in identity:
                self.get("checkpoints", identity["predecessor"])
            atomic_json(self._path("checkpoints", name), record, exclusive=True)
        # Successful hashing verifies artifact integrity, not training/source provenance.
        return record

    def aliases(self):
        path = self.root / "configs" / "aliases.json"
        if not path.exists():
            return {}
        value = schemas.schema(read_json(path), "aliases", {"aliases"})
        require(type(value["aliases"]) is dict, "Aliases must be an object")
        for alias, target in value["aliases"].items():
            schemas.identifier(alias)
            schemas.identifier(target)
        return value["aliases"]

    def set_alias(self, alias, target):
        schemas.identifier(alias)
        with locked(self.root / "configs" / ".registry.lock"):
            self.get("checkpoints", target)  # aliases point to exact IDs, never chained/latest scans
            require(not self._path("checkpoints", alias).exists(), "Alias collides with checkpoint ID")
            aliases = self.aliases()
            aliases[alias] = target
            atomic_json(self.root / "configs" / "aliases.json",
                        {"schema": "wla.deploy.aliases.v1", "aliases": aliases})

    def select(self, name, *, allow_alias=False):
        schemas.identifier(name)
        with locked(self.root / "configs" / ".registry.lock"):
            aliases = self.aliases()
            if name in aliases:
                require(allow_alias, "Alias selection requires --allow-alias")
                return self.get("checkpoints", aliases[name])
            return self.get("checkpoints", name)
