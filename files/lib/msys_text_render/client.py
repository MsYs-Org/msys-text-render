"""Python stdlib client and Tk PhotoImage cache for batch Xft rendering."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable, Iterable

from .protocol import (
    ProtocolError,
    WireRequest,
    decode_responses,
    encode_requests,
)


_DISPLAY = re.compile(r"^:[0-9]{1,5}(?:\.[0-9]{1,3})?$")
_METRIC = re.compile(
    r"requests=(?P<requests>[0-9]+).*?fonts=(?P<fonts>[0-9]+).*?"
    r"elapsed_ms=(?P<elapsed>[0-9.]+).*?pss_kib=(?P<pss>[0-9]+).*?"
    r"private_kib=(?P<private>[0-9]+)"
)


class TextRenderError(RuntimeError):
    pass


@dataclass(frozen=True)
class TextRequest:
    text: str
    pixels: int
    weight: str = "regular"
    foreground: str = "#111827"
    background: str = "#FFFFFF"

    def wire(self) -> WireRequest:
        if self.weight not in {"regular", "bold"}:
            raise ProtocolError("weight must be regular or bold")
        return WireRequest(
            self.text,
            self.pixels,
            self.weight == "bold",
            self.foreground,
            self.background,
        )


@dataclass(frozen=True)
class RenderedText:
    ppm: bytes
    width: int
    height: int
    advance: int


@dataclass(frozen=True)
class BatchMetrics:
    requests: int
    fonts: int
    elapsed_ms: float
    pss_kib: int
    private_kib: int


class BatchRenderer:
    def __init__(
        self,
        helper: str | os.PathLike[str],
        display: str,
        *,
        timeout: float = 15.0,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    ) -> None:
        try:
            resolved = Path(helper).resolve(strict=True)
        except OSError as exc:
            raise TextRenderError("renderer helper does not exist") from exc
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise TextRenderError("renderer helper must be an executable file")
        if _DISPLAY.fullmatch(display) is None:
            raise TextRenderError("DISPLAY must be local :N or :N.S")
        if not 0 < timeout <= 120:
            raise TextRenderError("timeout must be greater than zero and at most 120")
        self.helper = resolved
        self.display = display
        self.timeout = float(timeout)
        self._runner = runner
        self._cache: dict[TextRequest, RenderedText] = {}
        self._photo_cache: dict[tuple[int, TextRequest], Any] = {}
        self.last_metrics: BatchMetrics | None = None

    def render(self, requests: Iterable[TextRequest]) -> tuple[RenderedText, ...]:
        values = tuple(requests)
        if not values:
            return ()
        missing: list[TextRequest] = []
        seen: set[TextRequest] = set()
        for request in values:
            if request not in self._cache and request not in seen:
                request.wire()  # Fail locally before starting the helper.
                missing.append(request)
                seen.add(request)
        if missing:
            payload = encode_requests(request.wire() for request in missing)
            completed = self._runner(
                [str(self.helper)],
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.timeout,
                env={"DISPLAY": self.display},
                check=False,
            )
            stderr = completed.stderr.decode("utf-8", "replace")[:8192]
            if completed.returncode != 0:
                raise TextRenderError(
                    f"renderer helper failed rc={completed.returncode}: {stderr.strip()}"
                )
            try:
                responses = decode_responses(completed.stdout, len(missing))
            except ProtocolError as exc:
                raise TextRenderError(f"renderer returned invalid data: {exc}") from exc
            failures = [response.error for response in responses if response.status]
            if failures:
                raise TextRenderError(f"renderer rejected request: {failures[0]}")
            staged = {
                request: RenderedText(
                    response.ppm,
                    response.width,
                    response.height,
                    response.advance,
                )
                for request, response in zip(missing, responses, strict=True)
            }
            self._cache.update(staged)
            metric = _METRIC.search(stderr)
            self.last_metrics = (
                BatchMetrics(
                    int(metric.group("requests")),
                    int(metric.group("fonts")),
                    float(metric.group("elapsed")),
                    int(metric.group("pss")),
                    int(metric.group("private")),
                )
                if metric
                else None
            )
        return tuple(self._cache[request] for request in values)

    def photo_images(
        self,
        root: Any,
        requests: Iterable[TextRequest],
        *,
        photo_factory: Callable[..., Any] | None = None,
    ) -> tuple[Any, ...]:
        values = tuple(requests)
        rendered = self.render(values)
        if photo_factory is None:
            from tkinter import PhotoImage

            photo_factory = PhotoImage
        root_key = id(root.tk)
        images: list[Any] = []
        for request, result in zip(values, rendered, strict=True):
            key = (root_key, request)
            image = self._photo_cache.get(key)
            if image is None:
                image = photo_factory(master=root, data=result.ppm, format="PPM")
                self._photo_cache[key] = image
            images.append(image)
        return tuple(images)

    def clear_cache(self) -> None:
        self._photo_cache.clear()
        self._cache.clear()


__all__ = [
    "BatchMetrics",
    "BatchRenderer",
    "RenderedText",
    "TextRenderError",
    "TextRequest",
]
