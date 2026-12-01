"""Model access for the simulated user.

Which model plays the user is the operator's choice. A model is named as
`provider:model`, and credentials are read from environment variables only,
never from task files or command-line arguments.

    anthropic:<model>           Claude, official SDK         ANTHROPIC_API_KEY
    openai:<model>              OpenAI Chat Completions      OPENAI_API_KEY
    gemini:<model>              Gemini Interactions API      GEMINI_API_KEY
    openai-compatible:<model>   a server of one's own or a   PALE_USER_BASE_URL
                                relay that speaks Chat       (PALE_USER_API_KEY if
                                Completions (vLLM, Ollama,   the server wants one);
                                llama.cpp)                   without them
                                                             OPENAI_BASE_URL and
                                                             OPENAI_API_KEY
    claude-code:<model>         Claude through a signed-in   no key; the `claude`
                                Claude Code program, for     program on PATH or
                                trying things locally        PALE_USER_CLAUDE_BIN

Providers differ in how well they enforce a JSON schema, so every structured
reply is parsed and checked here as well (`complete_json`), whatever the
provider claims to guarantee.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from pale_user import claude_code
from pale_user.claude_code import served_with_version
from pale_user.served import Served

ENV_MODEL = "PALE_USER_MODEL"
ENV_BASE_URL = "PALE_USER_BASE_URL"
ENV_API_KEY = "PALE_USER_API_KEY"
ENV_JSON_MODE = "PALE_USER_JSON_MODE"
ENV_MAX_TOKENS = "PALE_USER_MAX_TOKENS"
ENV_TIMEOUT = "PALE_USER_TIMEOUT"
ENV_TEMPERATURE = "PALE_USER_TEMPERATURE"
ENV_CLAUDE_BIN = "PALE_USER_CLAUDE_BIN"

ANTHROPIC = "anthropic"
OPENAI = "openai"
GEMINI = "gemini"
COMPATIBLE = "openai-compatible"
CLAUDE_CODE = "claude-code"
PROVIDERS = (ANTHROPIC, OPENAI, GEMINI, COMPATIBLE, CLAUDE_CODE)
_ALIASES = {"claude": ANTHROPIC, "google": GEMINI, "compatible": COMPATIBLE, "local": COMPATIBLE}

# How the schema is passed to a Chat Completions server, strongest first.
JSON_SCHEMA = "schema"  # response_format json_schema
JSON_OBJECT = "object"  # response_format json_object, schema described in the prompt
JSON_PROMPT = "prompt"  # no response_format, schema described in the prompt
JSON_MODES = (JSON_SCHEMA, JSON_OBJECT, JSON_PROMPT)

OPENAI_URL = "https://api.openai.com/v1"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_API_REVISION = "2026-05-20"

_RETRY_DELAYS_S = (1.0, 4.0)
_RETRY_AFTER_CAP_S = 20.0


class LLMError(Exception):
    """The model call failed or returned nothing usable."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class ReplyFormatError(LLMError):
    """The model answered, but not in the form that was asked for.

    Unlike an outage, this is worth telling the model about on the next try.
    """


class LLM:
    """Minimal interface. Implement `complete` to plug in another provider."""

    name = "none"

    def complete(self, system: str, user: str, schema: Optional[Dict[str, Any]] = None) -> str:
        raise NotImplementedError

    @property
    def served(self) -> Served:
        """What the provider has reported so far; see `Served`."""
        if "_served" not in self.__dict__:
            self.__dict__["_served"] = Served(getattr(self, "effort", None))
        return self.__dict__["_served"]


# --------------------------------------------------------------------------
# Structured replies: parse and check locally, whatever the provider promises
# --------------------------------------------------------------------------

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_END = re.compile(r"</think>", re.IGNORECASE)
_FENCE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n?```\s*$", re.DOTALL)


def strip_reasoning(text: str) -> str:
    """Drop the reasoning some open models put in front of the answer.

    Handles a complete <think> block and a block whose opening tag is missing.
    """
    text = _THINK.sub("", text)
    ends = list(_THINK_END.finditer(text))
    if ends:
        text = text[ends[-1].end():]
    return text.strip()


def _loads(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def extract_json(text: str) -> Any:
    """Parse the JSON object in a model reply, tolerating fences, reasoning
    and stray prose around it."""
    text = text.strip()
    # A reply that is already clean JSON is taken as is, so that nothing
    # inside its strings is touched.
    value = _loads(text)
    if isinstance(value, dict):
        return value
    text = strip_reasoning(text)
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    value = _loads(text)
    if isinstance(value, dict):
        return value
    # Prose around the object may itself contain braces or a small example
    # object, so every candidate is read and the fullest one is taken.
    decoder = json.JSONDecoder()
    best: Optional[Dict[str, Any]] = None
    start = text.find("{")
    while start >= 0:
        try:
            value, length = decoder.raw_decode(text[start:])
        except ValueError:
            value, length = None, 1
        if isinstance(value, dict):
            if best is None or len(value) >= len(best):
                best = value
            start = text.find("{", start + length)
        else:
            start = text.find("{", start + 1)
    if best is None:
        raise ReplyFormatError("the reply contains no JSON object")
    return best


_TYPES: Dict[str, Callable[[Any], bool]] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "null": lambda v: v is None,
}


def schema_problems(value: Any, schema: Mapping[str, Any], path: str = "$") -> List[str]:
    """Check a value against the subset of JSON Schema this package uses.

    Covers type, enum, properties, required, additionalProperties: false and
    items. Other keywords are ignored.
    """
    problems: List[str] = []
    wanted = schema.get("type")
    if wanted is not None:
        names = wanted if isinstance(wanted, list) else [wanted]
        if not any(_TYPES.get(name, lambda v: True)(value) for name in names):
            return [f"{path}: expected {' or '.join(names)}"]
    if "enum" in schema and value not in schema["enum"]:
        allowed = ", ".join(json.dumps(option, ensure_ascii=False) for option in schema["enum"])
        problems.append(f"{path}: {value!r} is not one of the allowed values ({allowed})")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path}: missing '{key}'")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in properties:
                    problems.append(f"{path}: unexpected '{key}'")
        for key, sub in properties.items():
            if key in value:
                problems += schema_problems(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            problems += schema_problems(item, schema["items"], f"{path}[{index}]")
    return problems


def strict_problems(schema: Mapping[str, Any], path: str = "$") -> List[str]:
    """Why a schema would be rejected by providers that enforce schemas strictly.

    The common denominator: every object sets additionalProperties to false and
    lists all of its properties as required.
    """
    problems: List[str] = []
    if schema.get("type") == "object" or "properties" in schema:
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is not False:
            problems.append(f"{path}: additionalProperties must be false")
        missing = sorted(set(properties) - set(schema.get("required", [])))
        if missing:
            problems.append(f"{path}: not listed as required: {', '.join(missing)}")
        for key, sub in properties.items():
            if isinstance(sub, dict):
                problems += strict_problems(sub, f"{path}.{key}")
    if isinstance(schema.get("items"), dict):
        problems += strict_problems(schema["items"], f"{path}[]")
    return problems


def complete_json(llm: LLM, system: str, user: str, schema: Dict[str, Any]) -> Any:
    """Ask for a structured reply and return it parsed and checked."""
    value = extract_json(llm.complete(system, user, schema))
    problems = schema_problems(value, schema)
    if problems:
        raise ReplyFormatError("the reply does not match the schema: " + "; ".join(problems[:3]))
    return value


def _schema_instruction(schema: Mapping[str, Any]) -> str:
    return (
        "\n\nReply with a single JSON object and nothing else. It must match this JSON Schema:\n"
        + json.dumps(schema, ensure_ascii=False)
    )


# --------------------------------------------------------------------------
# HTTP transport (standard library only, so no provider SDK is required)
# --------------------------------------------------------------------------


def _snippet(raw: bytes, secret: Optional[str] = None) -> str:
    text = raw.decode("utf-8", "replace").strip().replace("\n", " ")
    if secret:
        text = text.replace(secret, "[key]")
    return text[:300]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirects are refused: following one would send the key to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)

# Sent with every request. Without it urllib sends "Python-urllib/3.x", which
# some providers' and relays' firewalls refuse outright (a relay answered 403
# with Cloudflare's code 1010 on 2026-11-24 to that agent and 200 to others).
USER_AGENT = "pale-infra"


def post_json(
    url: str,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
    timeout_s: float,
    sleep: Callable[[float], None] = time.sleep,
    secret: Optional[str] = None,
) -> Dict[str, Any]:
    """POST a JSON body and return the JSON reply.

    Any failure of the request is tried again, three tries in all: relays
    refuse a request now and then (even with 404) and answer the same one a
    moment later. After the last try the error says what each try got.
    Error messages carry the status and the start of the server's reply with
    the key removed, never the request headers.
    """
    data = json.dumps(body).encode("utf-8")
    request_headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers}
    failures: List[LLMError] = []
    for attempt in range(len(_RETRY_DELAYS_S) + 1):
        delay = _RETRY_DELAYS_S[min(attempt, len(_RETRY_DELAYS_S) - 1)]
        try:
            request = urllib.request.Request(url, data=data, headers=request_headers, method="POST")
            with _OPENER.open(request, timeout=timeout_s) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                detail = _snippet(exc.read(), secret)
            except (OSError, http.client.HTTPException):
                detail = ""
            failures.append(LLMError(f"model API returned status {exc.code}: {detail}", status=exc.code))
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if retry_after and retry_after.strip().isdigit():
                delay = min(float(retry_after), _RETRY_AFTER_CAP_S)
        except (OSError, http.client.HTTPException) as exc:
            # Connection refused, DNS failure, timeout, or a reply cut short.
            reason = getattr(exc, "reason", None) or exc.__class__.__name__
            failures.append(LLMError(f"could not reach the model API: {reason}"))
        except ValueError as exc:
            detail = str(exc).replace(secret, "[key]") if secret else str(exc)
            raise LLMError(f"the request could not be built: {detail[:200]}") from None
        else:
            parsed = _loads(raw.decode("utf-8", "replace"))
            if not isinstance(parsed, dict):
                raise LLMError(f"the model API returned an unexpected reply: {_snippet(raw, secret)}")
            return parsed
        if attempt < len(_RETRY_DELAYS_S):
            sleep(delay)
    last = failures[-1]
    if len({str(failure) for failure in failures}) == 1:
        raise LLMError(f"{last} ({len(failures)} tries)", status=last.status)
    tries = "; ".join(f"try {number}: {failure}" for number, failure in enumerate(failures, 1))
    raise LLMError(f"the model API failed {len(failures)} tries: {tries}", status=last.status)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


@dataclass
class ModelSettings:
    provider: str
    model: str
    base_url: Optional[str] = None
    api_key: Optional[str] = field(default=None, repr=False)
    json_mode: str = JSON_SCHEMA
    max_tokens: int = 4000
    timeout_s: float = 120.0
    temperature: Optional[float] = None

    @property
    def spec(self) -> str:
        return f"{self.provider}:{self.model}"


_SPEC_HELP = (
    "name the model as provider:model, for example anthropic:<model>, openai:<model>, "
    "gemini:<model>, openai-compatible:<model> or claude-code:<model>"
)


def parse_spec(spec: str) -> Tuple[str, str]:
    """Split `provider:model`. The model part may itself contain colons."""
    provider, sep, model = spec.strip().partition(":")
    provider = _ALIASES.get(provider.lower(), provider.lower())
    if not sep or not model.strip() or provider not in PROVIDERS:
        raise LLMError(f"cannot read the model name '{spec}': {_SPEC_HELP}")
    return provider, model.strip()


def _number(env: Mapping[str, str], key: str, cast: Callable[[str], Any], default: Any) -> Any:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        raise LLMError(f"{key} is not a number: '{raw}'") from None
    if not math.isfinite(value) or value < 0 or (value == 0 and key != ENV_TEMPERATURE):
        raise LLMError(f"{key} must be a positive number, got '{raw}'")
    return value


def _key(value: str, variable: str) -> Optional[str]:
    """A key from the environment. One with a line break or other control
    character in it is a pasting mistake and is refused, unseen."""
    value = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise LLMError(f"{variable} contains a line break or control character")
    return value or None


def _address(value: str, variable: str) -> str:
    if not value.lower().startswith(("http://", "https://")):
        raise LLMError(f"{variable} must start with http:// or https://, got '{value}'")
    return value


def resolve_settings(spec: Optional[str] = None, env: Optional[Mapping[str, str]] = None) -> ModelSettings:
    """Build settings from a model name and the environment.

    Raises LLMError with the name of the missing variable when something
    needed is not set.
    """
    env = os.environ if env is None else env
    spec = (spec or "").strip() or env.get(ENV_MODEL, "").strip()
    if not spec:
        raise LLMError(f"no model chosen: pass --model or set {ENV_MODEL}; {_SPEC_HELP}")
    provider, model = parse_spec(spec)
    settings = ModelSettings(
        provider=provider,
        model=model,
        max_tokens=_number(env, ENV_MAX_TOKENS, int, 4000),
        timeout_s=_number(env, ENV_TIMEOUT, float, 120.0),
        temperature=_number(env, ENV_TEMPERATURE, float, None),
    )
    json_mode = env.get(ENV_JSON_MODE, "").strip().lower() or JSON_SCHEMA
    if json_mode not in JSON_MODES:
        raise LLMError(f"{ENV_JSON_MODE} must be one of: {', '.join(JSON_MODES)}")
    settings.json_mode = json_mode

    if provider == OPENAI:
        settings.base_url = _address(env.get("OPENAI_BASE_URL", "").strip() or OPENAI_URL, "OPENAI_BASE_URL")
        settings.api_key = _key(env.get("OPENAI_API_KEY", ""), "OPENAI_API_KEY")
        if not settings.api_key:
            raise LLMError("OPENAI_API_KEY is not set")
    elif provider == GEMINI:
        settings.base_url = _address(env.get("GEMINI_BASE_URL", "").strip() or GEMINI_URL, "GEMINI_BASE_URL")
        settings.api_key = _key(env.get("GEMINI_API_KEY", ""), "GEMINI_API_KEY") or _key(
            env.get("GOOGLE_API_KEY", ""), "GOOGLE_API_KEY"
        )
        if not settings.api_key:
            raise LLMError("GEMINI_API_KEY is not set")
    elif provider == COMPATIBLE:
        # The server's address and key have names of their own. Without that address, the pair every
        # OpenAI client reads is taken, so that one server needs one pair of variables whoever asks it.
        # The two pairs are never mixed: a key goes only to the address it was named with.
        address, key = (ENV_BASE_URL, ENV_API_KEY) if env.get(ENV_BASE_URL, "").strip() \
            else ("OPENAI_BASE_URL", "OPENAI_API_KEY")
        settings.base_url = env.get(address, "").strip() or None
        settings.api_key = _key(env.get(key, ""), key)
        if not settings.base_url:
            raise LLMError(
                f"{ENV_BASE_URL} is not set, nor OPENAI_BASE_URL: give the server's address, "
                "for example http://localhost:8000/v1"
            )
        _address(settings.base_url, address)
    elif provider == CLAUDE_CODE:
        # Reuses base_url to carry the path of the program.
        settings.base_url = env.get(ENV_CLAUDE_BIN, "").strip() or shutil.which("claude")
        if not settings.base_url:
            raise LLMError(
                f"the 'claude' program was not found: put it on PATH or set {ENV_CLAUDE_BIN}"
            )
    return settings


# --------------------------------------------------------------------------
# Providers
# --------------------------------------------------------------------------


class AnthropicLLM(LLM):
    """Claude through the official SDK.

    Credentials come from the environment (ANTHROPIC_API_KEY or an `ant auth
    login` profile).
    """

    def __init__(
        self, model: str, effort: Optional[str] = "low", max_tokens: int = 4000, timeout_s: float = 120.0
    ) -> None:
        try:
            import anthropic
        except ModuleNotFoundError as exc:  # pragma: no cover
            raise LLMError("install the 'anthropic' package to use a Claude model") from exc
        self._anthropic = anthropic
        try:
            self._client = anthropic.Anthropic(timeout=timeout_s)
        except (anthropic.AnthropicError, TypeError) as exc:
            raise LLMError(f"cannot set up the Claude client: {exc}") from exc
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.name = f"{ANTHROPIC}:{model}"

    def complete(self, system: str, user: str, schema: Optional[Dict[str, Any]] = None) -> str:
        anthropic = self._anthropic
        # No effort: the API's default.
        output_config: Dict[str, Any] = {"effort": self.effort} if self.effort else {}
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        try:
            # Server-side fallback: if a safety classifier declines the request,
            # the API reruns it on a fallback model inside the same call.
            response = self._client.beta.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                **({"output_config": output_config} if output_config else {}),
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError as exc:
            raise LLMError("rate limited by the model API", status=429) from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(
                f"model API returned status {exc.status_code}: {exc.message}", status=exc.status_code
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("could not reach the model API") from exc
        except (anthropic.AnthropicError, TypeError) as exc:
            # Raised, for example, when no credentials can be found.
            raise LLMError(f"the Claude client failed: {exc}") from exc
        self.served.saw(model=getattr(response, "model", None))
        if response.stop_reason == "refusal":
            raise LLMError("the model declined the request")
        if response.stop_reason == "max_tokens":
            raise LLMError("the model ran out of output tokens")
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        if not text:
            raise LLMError("the model returned no text")
        return text


class ChatCompletionsLLM(LLM):
    """Any server that speaks the Chat Completions protocol.

    Used for OpenAI itself and for self-hosted open models. The two differ in
    three request details, set by `resolve`-time presets: the role that carries
    instructions, the name of the output-limit field, and whether an API key is
    required.
    """

    def __init__(
        self,
        settings: ModelSettings,
        instruction_role: str = "system",
        limit_field: str = "max_tokens",
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not settings.base_url:
            raise LLMError("no server address for the model")
        self.settings = settings
        self.url = settings.base_url.rstrip("/") + "/chat/completions"
        self.instruction_role = instruction_role
        self.limit_field = limit_field
        self.json_mode = settings.json_mode
        self.name = settings.spec
        self._sleep = sleep

    def _body(self, system: str, user: str, schema: Optional[Dict[str, Any]], mode: str) -> Dict[str, Any]:
        if schema is not None:
            # Stated in the prompt in every mode: some servers accept
            # response_format and then ignore it.
            system = system + _schema_instruction(schema)
        body: Dict[str, Any] = {
            "model": self.settings.model,
            "messages": [
                {"role": self.instruction_role, "content": system},
                {"role": "user", "content": user},
            ],
            self.limit_field: self.settings.max_tokens,
        }
        if self.settings.temperature is not None:
            body["temperature"] = self.settings.temperature
        if schema is not None and mode == JSON_SCHEMA:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "reply",
                    "schema": schema,
                    "strict": not strict_problems(schema),
                },
            }
        elif schema is not None and mode == JSON_OBJECT:
            body["response_format"] = {"type": "json_object"}
        return body

    def complete(self, system: str, user: str, schema: Optional[Dict[str, Any]] = None) -> str:
        headers = {}
        if self.settings.api_key:
            headers["Authorization"] = f"Bearer {self.settings.api_key}"
        modes = list(JSON_MODES[JSON_MODES.index(self.json_mode):]) if schema is not None else [JSON_PROMPT]
        reply: Optional[Dict[str, Any]] = None
        for position, mode in enumerate(modes):
            try:
                reply = post_json(
                    self.url, headers, self._body(system, user, schema, mode),
                    self.settings.timeout_s, self._sleep, self.settings.api_key,
                )
            except LLMError as exc:
                # A server that does not support this way of passing the schema
                # rejects the request, or fails while compiling the schema; fall
                # back to the next weaker way and remember it, since the reply is
                # checked locally in any case.
                if exc.status in (400, 404, 422, 500, 501) and position + 1 < len(modes):
                    continue
                raise
            self.json_mode = mode if schema is not None else self.json_mode
            break
        assert reply is not None
        self.served.saw(model=reply.get("model"))

        choices = reply.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LLMError("the model API returned no choices")
        choice = choices[0]
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        if message.get("refusal"):
            raise LLMError("the model declined the request")
        finish = choice.get("finish_reason")
        if finish == "length":
            raise LLMError("the model ran out of output tokens")
        if finish == "content_filter":
            raise LLMError("the reply was blocked by a content filter")
        content = message.get("content")
        text = strip_reasoning(content) if isinstance(content, str) else ""
        if not text:
            raise LLMError("the model returned no text")
        return text


class GeminiLLM(LLM):
    """Gemini through the Interactions API (stateless, nothing stored)."""

    def __init__(self, settings: ModelSettings, sleep: Callable[[float], None] = time.sleep) -> None:
        if not settings.base_url:
            raise LLMError("no server address for the model")
        self.settings = settings
        self.url = settings.base_url.rstrip("/") + "/interactions"
        self.name = settings.spec
        self._sleep = sleep

    def complete(self, system: str, user: str, schema: Optional[Dict[str, Any]] = None) -> str:
        generation: Dict[str, Any] = {"max_output_tokens": self.settings.max_tokens}
        if self.settings.temperature is not None:
            generation["temperature"] = self.settings.temperature
        body: Dict[str, Any] = {
            "model": self.settings.model,
            "system_instruction": system,
            "input": user,
            "generation_config": generation,
            "store": False,
        }
        if schema is not None:
            body["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": schema,
            }
        headers = {
            "x-goog-api-key": self.settings.api_key or "",
            "Api-Revision": GEMINI_API_REVISION,
        }
        reply = post_json(
            self.url, headers, body, self.settings.timeout_s, self._sleep, self.settings.api_key
        )

        self.served.saw(model=reply.get("model"))
        status = reply.get("status")
        if status == "incomplete":
            raise LLMError("the model ran out of output tokens")
        if status not in (None, "completed"):
            raise LLMError(f"the model API reported status '{status}'")
        parts: List[str] = []
        for step in reply.get("steps") or []:
            if isinstance(step, dict) and step.get("type") == "model_output":
                for item in step.get("content") or []:
                    if isinstance(item, dict) and item.get("type") == "text":
                        parts.append(str(item.get("text", "")))
        text = "".join(parts).strip()
        if not text:
            raise LLMError("the model returned no text")
        return text


class ClaudeCodeLLM(LLM):
    """Claude through a signed-in Claude Code program, run once per call.

    Needs no API key, which makes it handy for trying the simulator locally.
    Each call starts the program with our own system prompt, no tools, no MCP
    servers and no saved session, from an empty directory so that no project
    instructions are picked up.
    """

    def __init__(self, settings: ModelSettings, effort: Optional[str] = "low") -> None:
        if not settings.base_url:
            raise LLMError("the 'claude' program was not found")
        self.settings = settings
        self.program = settings.base_url
        self.name = settings.spec
        self.effort = effort  # None: the program's default

    @property
    def served(self) -> Served:
        return served_with_version(LLM.served.fget(self), self.program)

    def complete(self, system: str, user: str, schema: Optional[Dict[str, Any]] = None) -> str:
        extra = ["--json-schema", json.dumps(schema)] if schema is not None else []
        command = claude_code.command(self.program, self.settings.model, system, self.effort, [*extra, "--tools", ""])
        try:
            with tempfile.TemporaryDirectory(prefix="pale-user-") as empty:
                done = subprocess.run(
                    command, input=user, capture_output=True, text=True,
                    timeout=self.settings.timeout_s, cwd=empty,
                )
        except (OSError, ValueError) as exc:
            # Not found, not executable, a directory, or an argument it cannot take.
            raise LLMError(f"cannot run '{self.program}': {exc.__class__.__name__}") from exc
        except subprocess.TimeoutExpired as exc:
            raise LLMError("the 'claude' program did not answer in time") from exc
        try:
            reply, _ = claude_code.read_output(done.stdout, self.served)
        except ValueError:
            detail = (done.stderr or done.stdout).strip().replace("\n", " ")[:300]
            raise LLMError(f"the 'claude' program returned no result: {detail}") from None
        if not isinstance(reply, dict):
            raise LLMError("the 'claude' program returned an unexpected result")
        if reply.get("is_error"):
            raise LLMError(f"the 'claude' program reported an error: {str(reply.get('result'))[:300]}")
        if schema is not None and isinstance(reply.get("structured_output"), dict):
            return json.dumps(reply["structured_output"], ensure_ascii=False)
        text = reply.get("result")
        if not isinstance(text, str) or not text.strip():
            raise LLMError("the model returned no text")
        return text.strip()


EFFORT_PROVIDERS = (ANTHROPIC, CLAUDE_CODE)  # the providers whose effort can be set here


def make_llm(spec: Optional[str] = None, env: Optional[Mapping[str, str]] = None,
             effort: Optional[str] = "low") -> LLM:
    """Build the model named by `spec`, or by PALE_USER_MODEL when spec is empty.

    `effort` is for the providers in EFFORT_PROVIDERS (None: the provider's
    default); the others are not told one. The simulated user and the judge
    use "low".
    """
    settings = resolve_settings(spec, env)
    if settings.provider == ANTHROPIC:
        return AnthropicLLM(
            settings.model, effort=effort, max_tokens=settings.max_tokens, timeout_s=settings.timeout_s
        )
    if settings.provider == OPENAI:
        return ChatCompletionsLLM(
            settings, instruction_role="developer", limit_field="max_completion_tokens"
        )
    if settings.provider == GEMINI:
        return GeminiLLM(settings)
    if settings.provider == CLAUDE_CODE:
        return ClaudeCodeLLM(settings, effort=effort)
    return ChatCompletionsLLM(settings)


_CHECK_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
    "required": ["ok", "word"],
    "additionalProperties": False,
}


def check_model(llm: LLM) -> Dict[str, Any]:
    """One small structured request, to confirm that the key and model work."""
    started = time.monotonic()
    value = complete_json(
        llm,
        "You are checking a connection.",
        'Set "ok" to true and "word" to the word ready.',
        _CHECK_SCHEMA,
    )
    return {"reply": value, "seconds": round(time.monotonic() - started, 2)}
