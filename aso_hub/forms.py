"""Reading a submitted form, with the standard library."""
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs

from starlette.requests import Request

LIMIT = 100_000  # a key file is a few thousand characters
FILE_LIMIT = 10_000_000  # an uploaded report: a month of Amazon's rows is far less


class TooLarge(Exception):
    pass


class Form(dict):
    """Field name -> every value sent for it."""

    def text(self, name: str, default: str = "") -> str:
        return self[name][0].strip() if self.get(name) else default

    def secret(self, name: str) -> str:
        """A password exactly as typed."""
        return self[name][0] if self.get(name) else ""

    def all(self, name: str) -> list[str]:
        return [v.strip() for v in self.get(name, []) if v.strip()]

    def on(self, name: str) -> bool:
        return bool(self.get(name))


async def _body(request: Request, limit: int) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise TooLarge
    return body


async def read(request: Request) -> Form:
    body = await _body(request, LIMIT)
    return Form(parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True, max_num_fields=500))


async def read_file(request: Request, field: str = "file") -> tuple[str, bytes]:
    """The file chosen in an upload form (multipart/form-data) as (its name, its bytes);
    ("", b"") when none was chosen. Read with the standard library's MIME parser."""
    kind = request.headers.get("content-type", "")
    if not kind.lower().startswith("multipart/form-data") or "\r" in kind or "\n" in kind:
        return "", b""
    body = await _body(request, FILE_LIMIT)
    head = b"Content-Type: " + kind.encode("latin-1") + b"\r\n\r\n"
    message = BytesParser(policy=policy.HTTP).parsebytes(head + body)
    if not message.is_multipart():
        return "", b""
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") == field:
            name = (part.get_filename() or "").replace("\\", "/").rsplit("/", 1)[-1]
            return name, part.get_payload(decode=True) or b""
    return "", b""
