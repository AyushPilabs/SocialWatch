import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    raw: dict
    root: Path

    def __getitem__(self, k):
        return self.raw[k]

    def get(self, *keys, default=None):
        cur = self.raw
        for k in keys:
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    def path(self, key):
        p = Path(self.raw["paths"][key])
        p = p if p.is_absolute() else self.root / p
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def dsn(self):
        return os.environ.get("SOCIALWATCH_DSN") or self.raw["database"]["dsn"]

    def platform(self, name):
        return self.raw.get("platforms", {}).get(name, {})


def load(path=None) -> Config:
    path = Path(path or os.environ.get("SOCIALWATCH_CONFIG") or ROOT / "config.toml")
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return Config(raw=raw, root=path.resolve().parent)
