import json
import os
import tempfile
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import uuid4

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)


class ConnectionStoreError(Exception):
    pass


class UnknownConnectionError(Exception):
    pass


class MissingSecretError(Exception):
    pass


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


OptionalText = Annotated[str | None, BeforeValidator(_blank_to_none)]


class ConnectionDetails(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    endpoint_url: OptionalText = None
    region: str = Field(default="us-east-1", min_length=1)
    force_path_style: bool = True
    access_key_id: str = Field(min_length=1)

    @field_validator("endpoint_url")
    @classmethod
    def _check_scheme(cls, endpoint_url: str | None) -> str | None:
        if endpoint_url and not endpoint_url.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return endpoint_url


class ConnectionForm(ConnectionDetails):
    """Details as submitted; an absent secret key means "keep the saved one"."""

    secret_access_key: OptionalText = Field(default=None, repr=False)


class Connection(ConnectionDetails):
    id: str
    secret_access_key: str = Field(min_length=1, repr=False)


class PublicConnection(ConnectionDetails):
    id: str


_connection_list = TypeAdapter(list[Connection])


def default_store_path() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config_home) / "s3-browser" / "connections.json"


class ConnectionStore:
    def __init__(self, path: Path):
        self._path = path
        self._write_lock = Lock()

    def list_all(self) -> list[Connection]:
        try:
            return _connection_list.validate_json(self._path.read_bytes())
        except FileNotFoundError:
            return []
        except OSError as error:
            raise ConnectionStoreError(f"Cannot read {self._path}: {error.strerror}") from error
        except ValidationError as error:
            raise ConnectionStoreError(
                f"{self._path} is not a valid connections file. Fix or remove it."
            ) from error

    def get(self, connection_id: str) -> Connection:
        for connection in self.list_all():
            if connection.id == connection_id:
                return connection
        raise UnknownConnectionError

    def add(self, form: ConnectionForm) -> Connection:
        connection = _to_connection(form, uuid4().hex[:12], form.secret_access_key)
        with self._write_lock:
            self._write([*self.list_all(), connection])
        return connection

    def update(self, connection_id: str, form: ConnectionForm) -> Connection:
        with self._write_lock:
            saved = self.get(connection_id)
            updated = _to_connection(
                form, connection_id, form.secret_access_key or saved.secret_access_key
            )
            self._write([updated if entry.id == connection_id else entry for entry in self.list_all()])
        return updated

    def delete(self, connection_id: str) -> None:
        with self._write_lock:
            self.get(connection_id)
            self._write([entry for entry in self.list_all() if entry.id != connection_id])

    def _write(self, connections: list[Connection]) -> None:
        content = json.dumps([entry.model_dump() for entry in connections], indent=2)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # mkstemp creates the file readable by its owner only, and the
            # rename means a failed write cannot damage the saved connections.
            descriptor, temporary_path = tempfile.mkstemp(dir=self._path.parent)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                    file.write(content)
                os.replace(temporary_path, self._path)
            except BaseException:
                os.unlink(temporary_path)
                raise
        except OSError as error:
            raise ConnectionStoreError(f"Cannot save {self._path}: {error.strerror}") from error


def _to_connection(form: ConnectionForm, connection_id: str, secret: str | None) -> Connection:
    if not secret:
        raise MissingSecretError
    details = form.model_dump(exclude={"secret_access_key"})
    return Connection(id=connection_id, secret_access_key=secret, **details)
