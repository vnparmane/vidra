import json
import os
from dataclasses import dataclass, field

from .common import relative_path


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    token: str = field(repr=False)

    def __post_init__(self):
        if not all(isinstance(value, str) for value in (self.name, self.role, self.token)):
            raise ValueError("Principal names, roles, and tokens must be strings")
        if self.role not in {"viewer", "analyst", "admin"}:
            raise ValueError("Token roles must be viewer, analyst, or admin")
        if not self.name.strip() or len(self.name) > 80 or not 32 <= len(self.token) <= 1024 or not self.token.isascii() or any(character.isspace() for character in self.token):
            raise ValueError("Each principal needs a name and a token of at least 32 characters")


@dataclass(frozen=True)
class Settings:
    data_dir: str = "data"
    watch: bool = True
    poll_seconds: float = 5
    queue_batch: int = 20
    lease_seconds: int = 300
    retry_seconds: int = 5
    max_attempts: int = 3
    principals: tuple[Principal, ...] = ()

    def __post_init__(self):
        relative_path(self.data_dir)
        if not 0.05 <= self.poll_seconds <= 3600:
            raise ValueError("poll_seconds must be between 0.05 and 3600")
        if not 1 <= self.queue_batch <= 100 or not 1 <= self.max_attempts <= 10:
            raise ValueError("Queue batch or retry count is outside supported limits")
        if not 1 <= self.lease_seconds <= 86400 or not 0 <= self.retry_seconds <= 3600:
            raise ValueError("Invalid queue lease/retry settings")
        tokens = [principal.token for principal in self.principals]
        if len(tokens) != len(set(tokens)):
            raise ValueError("API tokens must be unique")

    @classmethod
    def from_env(cls, data_dir=None, watch=True):
        identities = json.loads(os.environ.get("EARTHWATCH_API_KEYS", "[]"))
        if not isinstance(identities, list):
            raise ValueError("EARTHWATCH_API_KEYS must be a JSON list of named role/token objects")
        if any(not isinstance(identity, dict) or set(identity) != {"name", "role", "token"} for identity in identities):
            raise ValueError("Each API identity must contain exactly name, role, and token")
        return cls(data_dir=data_dir or os.environ.get("EARTHWATCH_DATA", "data"), watch=watch,
                   poll_seconds=float(os.environ.get("EARTHWATCH_POLL_SECONDS", "5")),
                   principals=tuple(Principal(**identity) for identity in identities))