"""Durable provider-error remedies, independent of UI episodes and turn IDs.

Reservations precede input. An uncertain input consumes its reservation; neither
an idle frame nor a process restart refunds it. This module never sends input.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import os
import stat
import uuid
from urllib.parse import urlsplit
from pathlib import Path
import random
import re
import sqlite3
import time


# 2026-10-20 user rule: Azure "different resource" also auto-sends 任务请继续 under the same bounded backoff.
# 2026-10-31 user rule: terminal high-demand, encrypted-content and repaired binding failures
# enter recovery immediately, retaining the original native failure reservation.
LOCAL_UPSTREAM_409 = 'http_409_upstream_failed'
_LOCAL_UPSTREAM_409_BANNER = re.compile(
    r'unexpectedstatus409conflict:[a-z0-9][a-z0-9._-]{0,127}:upstreamrequestfailed,'
    r'url:http://(?:127\.0\.0\.1|localhost|\[::1\]):([1-9][0-9]{0,4})/v1/responses')
RETRYABLE = frozenset({LOCAL_UPSTREAM_409, 'rate_limit', 'resource_mismatch', 'upstream_invalid', 'budget_pool_exhausted', 'invalid_encrypted_content', 'encrypted_function_output', 'sse_idle_timeout', 'session_binding_invalid', 'high_demand', 'http_500', 'http_502', 'http_503', 'http_504', 'http_524', 'compaction_cooldown'})
IMMEDIATE_RECOVERY = frozenset({'rate_limit', 'invalid_encrypted_content', 'encrypted_function_output', 'sse_idle_timeout', 'session_binding_invalid', 'high_demand', 'http_500', 'http_502', 'http_503', 'http_504', 'http_524', 'upstream_invalid'})
BLOCKED_REASONS = {
    'token_exhausted': 'provider token out of quota; needs a new key or a top-up',
    'http_400': 'provider request rejected (400); inspect parameters/protocol; session preserved',
    'http_401': 'provider authentication rejected (401); verify credentials/quota; session preserved',
    'http_403': 'provider permission rejected (403); verify access policy; session preserved',
    'http_413': 'provider rejected an oversized request (413); resolve payload or upstream size limit before retrying; session preserved',
    'deployment_not_found': 'provider has no deployment matching the requested model; restore the deployment; session and model preserved',
    'model_unavailable_for_group': 'provider group or gateway does not serve the selected model; check the original group/station and model',
    'model_not_served': 'gateway does not serve the selected model; restore model access before retrying',
    'billing_exhausted': 'provider explicitly reported insufficient balance; top up the original account; session preserved',
    'invalid_request': 'provider rejected the request; inspect parameters/protocol; session preserved',
    'provider_error_unknown': 'unrecognized structured provider error; inspect original failure before retrying; session preserved',
}
BLOCKED = frozenset(BLOCKED_REASONS)
RATE_LIMIT_RECOVERY_INTERVAL = 0.25
RATE_LIMIT_PROVIDER_SPACING = 0.05
TRANSIENT_RECOVERY_DELAYS = (15, 30, 60, 120)


class ProviderRetryEvidenceError(ValueError):
    """The caller lacks a dated, bound failure; the ledger was not accessed."""


BUDGET_POOL_SENTENCE = 'budgetpoolquotahasbeenexhausted.'
BUDGET_POOL_BANNER_RE = re.compile(r'unexpectedstatus(?:code)?[:=]?402paymentrequired:' + re.escape(BUDGET_POOL_SENTENCE))


# Both names must be DNS hostnames. No userinfo, port, query or path alternatives.
_DNS_LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
_DNS_NAME = rf'(?=[a-z0-9.-]{{1,253}}(?:/|:))(?:{_DNS_LABEL}\.)+[a-z]{{2,63}}'
# Fold only the case-insensitive parts. The URL path must match at its own position.
_RESPONSE_ENDPOINT = r'(?-i:/v1/responses)'
_PROXY_DNS_LAST = (r'(?:[a-z0-9][a-z0-9._-]{0,127}:)?post"https://'
                   + _DNS_NAME + _RESPONSE_ENDPOINT + r'":proxyconnecttcp:dialtcp:lookup'
                   + _DNS_NAME + r':nosuchhost')


_PROXY_SOCKS_LAST = (r'(?:[a-z0-9][a-z0-9._-]{0,127}:)?post"https://(?P<upstream>'
                     + _DNS_NAME + ')' + _RESPONSE_ENDPOINT + r'":socksconnecttcp'
                     r'(?P<ipv4>[0-9]{1,3}(?:\.[0-9]{1,3}){3}):(?P<port>[1-9][0-9]{0,4})'
                     r'->(?P=upstream):443:eof')


def compaction_cooldown_seconds(message):
    """Recognize only the conversation-only no-summary or exact proxy transport cooldown.

    Require the complete native remote-compact envelope with null code/param.
    Extra fields, status wrappers, duplicate keys and other causes fail closed.
    This is separate from provider-wide Retry-After parsing.
    """
    if not isinstance(message, str) or len(message) > 8192:
        return None
    compact = re.sub(r'\s+', '', message).lstrip('■⚠└')
    prefix = 'errorrunningremotecompacttask:'
    if not compact.lower().startswith(prefix):
        return None
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate error field')
            result[key] = value
        return result
    try:
        payload = json.loads(compact[len(prefix):], object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return None
    error = payload.get('error') if isinstance(payload, dict) else None
    if (not isinstance(error, dict) or set(payload) != {'error'}
            or set(error) != {'message', 'type', 'param', 'code'}
            or error['type'] != 'invalid_request_error'
            or error['code'] is not None or error['param'] is not None
            or not isinstance(error['message'], str)):
        return None
    match = re.fullmatch(
        r'compaction:[a-z0-9][a-z0-9._:/-]{0,199}'
        r'failedtosummarisethisconversation[1-9]\d{0,5}timesinarow'
        r'\(last:(?:themodelwrotenosummary|' + _PROXY_DNS_LAST + '|' + _PROXY_SOCKS_LAST + r')\);'
        r'magpiedoesn\'taskitagainfor'
        r'(?:(?P<minutes>[0-9]{1,3})m)?(?P<seconds>[0-9]{1,2})s,'
        r'soacompactionthatcan\'tsucceedisn\'tpaidforoverandover\.'
        r'pickanothermodelforthisconversation,oragroupwhosecompactionrulesendsittoonethatanswers',
        error['message'], flags=re.IGNORECASE | re.ASCII)
    if not match or int(match['seconds']) >= 60:
        return None
    if match['ipv4']:
        import ipaddress
        try:
            ipaddress.IPv4Address(match['ipv4'])
        except ValueError:
            return None
        if int(match['port']) > 65535:
            return None
    seconds = int(match['minutes'] or 0) * 60 + int(match['seconds'])
    return seconds if 0 < seconds <= 3600 else None


_MODEL_NAME = r'"[a-z0-9._:\[\]/-]{1,200}"'
_ROUTED_MODEL = r'[a-z0-9_-]{1,64}/[a-z0-9][a-z0-9._:/-]{0,198}(?<!\.)'
_MODEL_LIST = rf'{_ROUTED_MODEL}(?:,{_ROUTED_MODEL}){{0,127}}'
_ROUTING_HELP = re.escape(
    "nameamodelasprovider/model(as/v1/modelslistsit),aroutinggroup'sidorname,"
    "orabaremodelid(oneservedbyseveralprovidersgoestothegroupmagpiefoundforit,"
    "elsetothefirstofthemintheprovidersorder);ithas")
_SUGGESTIONS = rf'(?:;didyoumean{_MODEL_LIST}(?:\?(?:{_ROUTING_HELP}{_MODEL_LIST})?|\.\.\.))?'
_RESPONSE_URL = r'(?:,url:https?://(?:[a-z0-9.-]+|\[[a-f0-9:]+\])(?::\d{1,5})?/(?:[a-z0-9._/-]*/)?v1/responses)?'
_MODEL_SERVICE_BANNER = re.compile(
    r'(?:(?:streamdisconnectedbeforecompletion:|'
    r'(?:unexpectedstatus(?:code)?|unknownstatuscode|http(?:/\d(?:\.\d)?)?|laststatus)'
    r'[:=]?(?:403(?:forbidden)?|404(?:notfound)?|502(?:badgateway)?):)){0,4}'
    r'(?!(?:documentation|example|quoted|sample):)(?:[a-z0-9_\u4e00-\u9fff.-]{1,64}:)?'
    r'(?:(?P<not_served>magpieknowsnomodel' + _MODEL_NAME + _SUGGESTIONS +
    r'|model' + _MODEL_NAME + r'issetnottobeservedbyanyaccountorkey)'
    r'|model' + _MODEL_NAME + r'isnot(?:availablefor|supportedbyanyconfiguredaccountin)thisgroup'
    r'|modelnotallowedforthegatewaykey)\.?' + _RESPONSE_URL)


def _model_service_error(detail):
    match = _MODEL_SERVICE_BANNER.fullmatch(detail.lstrip('■⚠└'))
    if match:
        return 'model_not_served' if match['not_served'] else 'model_unavailable_for_group'
    return None


def local_upstream_409(compact):
    """Match the complete native loopback Responses banner across terminal wraps."""
    match = _LOCAL_UPSTREAM_409_BANNER.fullmatch(compact.lstrip('■⚠└'))
    return bool(match and int(match[1]) <= 65535)


def local_409_card(message):
    """A wrapping-insensitive card identifier. The Responses path is case sensitive."""
    text = re.sub(r'\s+', '', str(message)).lstrip('■⚠└')
    if not text.isascii() or not text.endswith('/v1/responses') or not local_upstream_409(text.lower()):
        return ''
    return hashlib.sha256(text.lower().encode()).hexdigest()


def local_409_proof(turn):
    """Freeze the native failure across persistence and connected input checks."""
    evidence = {key: turn.get(key) for key in (
        'session_id', 'turn_id', 'at', 'pid', 'birth', 'process_start', 'model_provider',
        'signature', 'terminal_tail', 'error')}
    try:
        payload = json.dumps(evidence, sort_keys=True, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError, RecursionError):
        return ''
    return hashlib.sha256(payload.encode()).hexdigest()


def bind_local_409(runtime, state, turn, *, reserved):
    """A subsequent check cannot adopt another valid 409 on the same turn."""
    error = turn.get('error')
    card = local_409_card(error.get('message')) if isinstance(error, dict) else ''
    if not card or (state.local_409_card and card != state.local_409_card):
        return False
    proof = local_409_proof(turn)
    if not proof:
        return False
    # This is an in-memory preview, never a durable permission after restart.
    if reserved:
        return getattr(runtime, '_local_409_preview', None) == proof
    runtime._local_409_preview = proof
    return True


_CONFLICT_STATUS = re.compile(
    r'(?:unexpectedstatus(?:code)?|unknownstatuscode|statuscode|http(?:/\d(?:\.\d)?)?|laststatus)'
    r'[:=]?409(?!\d)')


_HARD_STATUS = re.compile(
    r'(?:unexpectedstatus(?:code)?|unknownstatuscode|statuscode|http(?:/\d(?:\.\d)?)?|laststatus)'
    r'[:=]?(401|403|413)(?!\d)')


def _hard_failure(compact):
    """Concrete provider refusals outrank a transport, 30013 or 429 wrapper."""
    if any(token in compact for token in ('用户额度不足', '余额不足', 'insufficientbalance',
            'insufficient_balance', 'creditbalancetoolow', 'insufficientcredits', 'insufficient_credits')):
        return 'billing_exhausted'
    if any(token in compact for token in ('insufficient_quota', 'yourquotahasbeenexhausted',
                                         'freequotaexhausted', 'remainingquota:0')):
        return 'token_exhausted'
    status = _HARD_STATUS.search(compact)
    if status:
        if status[1] == '401' and any(token in compact for token in (
                '额度已用尽', 'remainquota', 'quotaexceeded')):
            return 'token_exhausted'
        return 'http_' + status[1]
    start = compact.find('{')
    if start < 0:
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(compact[start:])
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    response = payload.get('response') if payload.get('type') == 'response.failed' else None
    for obj in (payload.get('error'), response.get('error') if isinstance(response, dict) else None):
        if not isinstance(obj, dict):
            continue
        for key in ('status', 'status_code', 'code', 'type'):
            value = str(obj.get(key))
            if value in ('401', '403', '413'):
                return 'http_' + value
            if value in ('invalid_api_key', 'authentication_error', 'unauthorized'):
                return 'http_401'
            if value in ('permission_denied', 'permission_error', 'forbidden'):
                return 'http_403'
    return None


def native_failure_veto(error):
    """Recheck original HTTP evidence even if an older Goal reports a stream error."""
    if not isinstance(error, dict):
        return None
    statuses = _response_statuses(error)
    for code in statuses:
        if str(code) in ('401', '403', '413'):
            return 'http_' + str(code)
    # A remote compact cooldown is valid only without contrary HTTP evidence.
    # Some app-server releases expose transport details under different names.
    if compaction_cooldown_seconds(error.get('message')) is not None:
        if statuses:
            return 'http_400' if 400 in statuses else 'provider_error_unknown'
        for key in ('codex_error_info', 'codexErrorInfo'):
            info = error.get(key)
            if isinstance(info, dict) and any(
                    isinstance(detail, dict) and ('http_status_code' in detail or 'httpStatusCode' in detail)
                    for detail in (info, *info.values())):
                return 'provider_error_unknown'
    return _hard_failure(re.sub(r'\s+', '', str(error.get('message') or '')).lower())


def conflict_kind(compact, *, message, native=False):
    """Resolve an HTTP conflict before matching any embedded retry text."""
    prefix = compact.lstrip('■⚠└')
    if prefix.startswith('unexpectedstatus409conflict:') and local_409_card(message):
        return LOCAL_UPSTREAM_409
    if (prefix.startswith(('unexpectedstatus409', 'unexpectedstatuscode409',
                           'streamdisconnectedbeforecompletion:'))
            and not re.search(r'(?:unexpectedstatus(?:code)?|unknownstatuscode|statuscode|http(?:/\d(?:\.\d)?)?|laststatus)'
                              r'[:=]?(?!409)[1-5]\d{2}(?!\d)', compact)
            and 'sessionbindinginvalidated:' in compact
            and 'themodelthissessionisboundtocannolongerserveit;' in compact
            and 'restartthetaskwithanewsessionid' in compact
            and re.search(r'code=30013(?!\d)', compact)):
        if '{' in compact:
            return _hard_failure(compact) or 'provider_error_unknown'
        return _hard_failure(compact) or 'session_binding_invalid'
    if native or _CONFLICT_STATUS.search(prefix):
        return 'provider_error_unknown'
    return None


def _plain_native_error(compact):
    """Concrete terminal causes without JSON; callers supply native/UI proof."""
    prefix = compact.lstrip('■⚠└')
    service_error = _model_service_error(prefix)
    if service_error:
        return service_error
    if re.search(r'(?:unexpectedstatus(?:code)?|unknownstatuscode|http)[:=]?(401|403)(?!\d)', prefix):
        return None  # Preserve existing authentication/quota classification.
    if any(token in compact for token in ('insufficient_quota', 'yourquotahasbeenexhausted',
                                          'freequotaexhausted', 'remainingquota:0')):
        return 'token_exhausted'
    # A measured HTTP200 SSE failure carries the upstream status in the
    # native terminal sentence, without JSON or an HTTP status prefix. Keep
    # this complete 503 form ahead of the generic stream-disconnect wrapper
    # so it uses the original durable provider budget and transient backoff.
    if re.fullmatch(
            r'streamdisconnectedbeforecompletion:'
            r'(?:[a-z0-9._-]{1,128}:)?'
            r'servicetemporarilyunavailable\(503:youcanretryyourrequest\)', prefix):
        return 'http_503'
    # Exact native output-decoding failure; this is not strict IEC and must
    # not select compact, request repair, or a different session/provider.
    detail = 'encryptedfunctionoutputcontentcouldnotbedecryptedordecoded.'
    if prefix in {detail, 'streamdisconnectedbeforecompletion:' + detail}:
        return 'encrypted_function_output'
    # A complete terminal SSE idle timeout follows the original retry budget.
    detail = 'idletimeoutwaitingforsse'
    if prefix in {detail, 'streamdisconnectedbeforecompletion:' + detail}:
        return 'sse_idle_timeout'
    if (prefix.startswith('ratelimitexceeded:')
            or ('yourrequeststo' in compact and 'haveexceededtokenratelimit' in compact)):
        return 'rate_limit'
    return None


def _budget_pool_error(error, prefix, payload):
    """Parsed error object: exact budget-pool message plus an authoritative 402.

    error.status and any numeric error.code must all be 402; without them the
    native banner prefix must say 402. A top-level or nested example 402 is
    never authority, and specific blockers are classified before this check.
    """
    detail = error.get('message')
    if not isinstance(detail, str) or not detail.startswith(BUDGET_POOL_SENTENCE):
        return False
    outer = [str(payload[key]) for key in ('status', 'code')
             if type(payload.get(key)) is int or (isinstance(payload.get(key), str) and payload[key].isdigit())]
    if any(value != '402' for value in outer):
        return False
    inner = [str(error[key]) for key in ('status', 'code')
             if type(error.get(key)) is int or (isinstance(error.get(key), str) and error[key].isdigit())]
    if inner:
        return all(value == '402' for value in inner)
    return bool(re.fullmatch(r'unexpectedstatus(?:code)?[:=]?402paymentrequired:?', prefix))


def structured_error_type(message):
    """Classify specific provider failures, including hard-wrapped JSON/text.

    Callers must first establish a live error card or a native failed turn.
    This is not a detector for arbitrary transcript, documentation or drafts.
    The error's type/code and resource ownership take priority over a generic
    stream-disconnected wrapper; a missing HTTP status must not imply health.
    """
    compact = re.sub(r'\s+', '', str(message)).lower()
    if compact.lstrip('■⚠└').startswith(('documentation:', 'example:', 'quoted:', 'sample:')):
        return None
    conflict = conflict_kind(compact, message=message)
    if conflict is not None:
        return conflict
    # A completed remote compact can fail with a plain nginx HTML 413, without
    # a JSON error envelope. Repeating that payload cannot fix its size. Keep
    # the exact status ahead of generic stream/high-demand wrappers, including
    # terminal hard wraps, so the shared UI/native classifier reports a block.
    if re.search(
            r'(?:unexpectedstatus(?:code)?|unknownstatuscode|http(?:/\d(?:\.\d)?)?|laststatus)'
            r'[:=]?413(?!\d)', compact):
        return 'http_413'
    # These measured failures have no JSON envelope. Preserve their concrete
    # cause before callers consider an outer stream/high-demand/HTTP wrapper.
    deployment = ('couldnotfindanexistingdeploymenttomatchthemodelintherequest.'
                  'pleaseverifythemodelmatchesanexistingdeploymentintheaccount.')
    if deployment in compact:
        return 'deployment_not_found'
    if any(token in compact for token in (
            '用户额度不足', '余额不足', 'insufficientbalance', 'insufficient_balance',
            'creditbalancetoolow', 'insufficientcredits', 'insufficient_credits')):
        return 'billing_exhausted'
    start = compact.find('{')
    if start < 0:
        # 2026-10-20 user rule: only the complete native budget-pool 402 banner is retryable.
        return ('budget_pool_exhausted' if BUDGET_POOL_BANNER_RE.match(compact.lstrip('■⚠└'))
                else _plain_native_error(compact))
    prefix = compact[:start].lstrip('■⚠└')
    if prefix.startswith(('documentation:', 'example:', 'quoted:', 'sample:')):
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(compact[start:])
    except ValueError:
        return None
    error = payload.get('error') if isinstance(payload, dict) else None
    # Responses SSE carries the provider failure in response.error. A model
    # rejection inside this event outranks the outer transport status.
    if isinstance(payload, dict) and payload.get('type') == 'response.failed':
        response = payload.get('response')
        if isinstance(response, dict) and isinstance(response.get('error'), dict):
            nested = response['error'].get('message')
            if isinstance(nested, str) and (service_error := _model_service_error(nested)):
                return service_error
    if not isinstance(error, dict) or not error:
        return None
    codes = {error[key] for key in ('code', 'type') if isinstance(error.get(key), str)}
    detail = error.get('message') if isinstance(error.get('message'), str) else ''
    service_error = _model_service_error(detail)
    if service_error:
        return service_error
    if blocker := _hard_failure(compact):
        return blocker
    if codes & {'deployment_not_found', 'deploymentnotfound', 'model_not_found'}:
        return 'deployment_not_found'
    if (codes & {'resource_mismatch', 'resource_mismatch_error'} or (
            'therequesteditemwascreatedunderadifferent' in detail
            and 'openairesource' in detail and 'usethesameresource' in detail)):
        return 'resource_mismatch'
    if 'insufficient_quota' in codes:
        return 'token_exhausted'
    if 'invalid_encrypted_content' in codes:
        if 'badresponsestatuscode400' in detail:
            return 'encrypted_function_output'
        return 'invalid_encrypted_content'
    # Whitespace has been removed to join native hard wraps, so a status
    # description immediately follows the last digit (429TooManyRequests).
    # A word boundary would reject this normal banner; reject another digit.
    status = re.search(
        r'(?:unexpectedstatus(?:code)?|unknownstatuscode|http(?:/\d(?:\.\d)?)?|laststatus)'
        r'[:=]?(400|401|403|429|500|502|503|504|524)(?!\d)', prefix)
    if status and status[1] in {'401', '403'}:
        if status[1] == '401' and any(token in compact for token in (
                '额度已用尽', 'remainquota', 'insufficient_quota', 'quotaexceeded')):
            return 'token_exhausted'
        return 'http_' + status[1]
    if _budget_pool_error(error, prefix, payload):
        return 'budget_pool_exhausted'
    # Preserve the known parameter remedy even when providers emit a null
    # code and only put the 400 status in the message. Ownership, encrypted
    # content, quota and authentication failures above remain blockers.
    if ((error.get('param') == 'prompt_cache_retention' or 'prompt_cache_retention' in detail)
            and ('invalid_parameter' in codes or re.search(r'(?<!\d)400(?!\d)', compact))):
        return 'prompt_cache'
    # A specific rate-limit code is more informative than the generic
    # invalid_request_error type used by some providers for every failure.
    if codes & {'rate_limit_exceeded', 'rate_limit_error', 'rate_limited'}:
        return 'rate_limit'
    # The measured masked upstream failure may succeed after the upstream
    # recovers. Only this exact null-code, empty-param envelope is retryable;
    # concrete parameter, ownership, quota and authentication errors keep
    # their existing classifications. A trace identifies the failed request,
    # but is not evidence that a local parameter or model needs changing.
    if (set(payload) == {'error'} and set(error) == {'message', 'type', 'param', 'code'}
            and error['type'] == 'invalid_request_error'
            and error['param'] == '' and error['code'] is None
            and re.fullmatch(r'upstreamrejectedtherequestasinvalid\[trace_id=[0-9a-f]{32}\]', detail)
            and (status is None or status[1] in {'400', '500', '502', '503', '504', '524'})):
        return 'upstream_invalid'
    if compaction_cooldown_seconds(message) is not None:
        return 'compaction_cooldown'
    if codes & {'invalid_request_error', 'invalid_request', 'invalid_parameter'}:
        return 'invalid_request'
    # Explicit status still classifies message-only/unknown envelopes.
    if status:
        return 'rate_limit' if status[1] == '429' else 'http_' + status[1]
    return 'provider_error_unknown'


@dataclass(frozen=True)
class ProviderRetryDecision:
    """One transaction's result; never a shared last-verdict or send grant."""
    allowed: bool
    reason_code: str
    retry_at: float = 0.0


def retry_after(message, observed_at):
    """Return the server's absolute floor (seconds or RFC HTTP date)."""
    deadlines = []
    for match in re.finditer(r'(?im)\bretry-after\s*["\']?\s*[:=]\s*["\']?([^\r\n"\'}]+)', str(message)):
        value = match.group(1).strip()
        try:
            if re.fullmatch(r'\d+(?:\.\d+)?', value):
                deadline = observed_at + float(value)
            else:
                parsed = parsedate_to_datetime(value)
                if parsed.tzinfo is None:
                    continue
                deadline = parsed.timestamp()
            if math.isfinite(deadline):
                deadlines.append(max(observed_at, deadline))
        except (ValueError, OverflowError, TypeError):
            continue
    return max(deadlines, default=0.0)


class ProviderRetryStore:
    def __init__(self, path, *, clock=time.time, jitter=None):
        self.path = Path(path)
        self.clock = clock
        self.jitter = jitter or (lambda: random.SystemRandom().uniform(0, .1))

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=2)
        try:
            connection.execute('PRAGMA synchronous=FULL')
            connection.execute('CREATE TABLE IF NOT EXISTS episodes (identity TEXT PRIMARY KEY, record TEXT NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS cooldowns (provider TEXT PRIMARY KEY, until REAL NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS server_floors (provider TEXT PRIMARY KEY, until REAL NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS waiters (identity TEXT PRIMARY KEY, provider TEXT NOT NULL, stamp TEXT NOT NULL, queued_at REAL NOT NULL, seen_at REAL NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS rate_slots (provider TEXT PRIMARY KEY, until REAL NOT NULL)')
            connection.execute('BEGIN IMMEDIATE')
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def identity(session, provider):
        if (not isinstance(session, str) or not session.strip()
                or not isinstance(provider, str) or not provider.strip()):
            raise ProviderRetryEvidenceError('provider retry requires original session and provider identity')
        return hashlib.sha256(json.dumps([session, provider]).encode()).hexdigest()

    @staticmethod
    def _save(connection, key, record):
        connection.execute('INSERT OR REPLACE INTO episodes VALUES (?, ?)', (key, json.dumps(record)))

    def _pin_legacy_anchor(self, connection, key, record):
        # Older ledgers stored reservation + 120 seconds, but no reservation
        # timestamp. Preserve that conservative estimate before a new failure
        # changes due; otherwise every observation restarts the 900-second wait.
        if (record['count'] >= 4 and 'last_reserved_at' not in record
                and 'legacy_recovery_anchor' not in record):
            record['legacy_recovery_anchor'] = record['due'] - 120
            self._save(connection, key, record)

    def _pin_latest_failure(self, connection, key, record):
        # JSON preserves the original insertion order. Older ledgers retained
        # observations in that order, but only remembered the last reservation.
        # Pin their latest observation once; an old caller must not promote an
        # earlier unreserved (or previously reserved) failure after a restart.
        if 'latest_stamp' not in record:
            record['latest_stamp'] = next(reversed(record['seen']), None)
            self._save(connection, key, record)

    def observe(self, session, provider, turn, error_type, message, at, *, server_floor=0.0, herdr_429=False):
        """Observe one original failure; repeated polls never move its deadline."""
        if error_type not in RETRYABLE:
            return None
        if herdr_429 and error_type != 'rate_limit':
            raise ProviderRetryEvidenceError('Herdr 429 requires a native rate limit')
        if (type(server_floor) not in (float, int) or not math.isfinite(server_floor)
                or server_floor < 0 or server_floor and error_type != 'rate_limit'):
            raise ProviderRetryEvidenceError('invalid native response floor')
        if (not isinstance(turn, str) or not turn.strip() or type(at) not in (int, float)
                or not math.isfinite(at) or at <= 0):
            raise ProviderRetryEvidenceError('provider retry requires dated original failed turn')
        local_seconds = compaction_cooldown_seconds(message) if error_type == 'compaction_cooldown' else None
        if error_type == 'compaction_cooldown' and local_seconds is None:
            raise ProviderRetryEvidenceError('compaction retry requires the complete bounded native cooldown')
        key = self.identity(session, provider)
        with self.transaction() as connection:
            row = connection.execute('SELECT record FROM episodes WHERE identity=?', (key,)).fetchone()
            record = json.loads(row[0]) if row else dict(count=0, failure_at=0, success_at=0, seen={})
            self._pin_legacy_anchor(connection, key, record)
            self._pin_latest_failure(connection, key, record)
            if at <= record['success_at'] or at < record['failure_at']:
                return None
            stamp = hashlib.sha256(json.dumps([turn, float(at), error_type, message]).encode()).hexdigest()
            if stamp not in record['seen']:
                # Once a time bucket has been pruned, an unknown stamp in it
                # cannot be distinguished from replay. Keep a durable time
                # floor instead of forgetting that ambiguity on restart.
                if at <= record.get('history_floor_at', 0):
                    return None
                now = self.clock()
                delay = (RATE_LIMIT_RECOVERY_INTERVAL if error_type in IMMEDIATE_RECOVERY
                         else TRANSIENT_RECOVERY_DELAYS[min(record['count'], 3)])
                noise = float(self.jitter())
                if not math.isfinite(noise) or not 0 <= noise <= .1:
                    raise ValueError('invalid retry jitter')
                server = 0.0 if local_seconds is not None else max(server_floor, retry_after(message, at))
                if local_seconds is not None:
                    # Duration starts at the native failure, not the first
                    # poll. Keep the existing episode and capped backoff.
                    deadline = max(at + local_seconds, at + delay * (1 + noise))
                    record.setdefault('session_cooldowns', {})[stamp] = at + local_seconds
                else:
                    deadline = max((at + delay if error_type in IMMEDIATE_RECOVERY else now + delay * (1 + noise)), server)
                record['seen'][stamp] = deadline
                observed_at = record.setdefault('seen_at', {})
                observed_at[stamp] = at
                # Keep bounded history without turning sustained transient load
                # into a permanent stop. Legacy observations have no individual
                # timestamp, so retire their last known time conservatively.
                while len(record['seen']) > 256:
                    retired = next(iter(record['seen']))
                    del record['seen'][retired]
                    record.get('session_cooldowns', {}).pop(retired, None)
                    record['history_floor_at'] = max(record.get('history_floor_at', 0),
                        observed_at.pop(retired, record['failure_at']))
                record['latest_stamp'] = stamp
                # Only native structured 429s without a provider deadline opt in.
                if herdr_429 and not server:
                    record['herdr_429_stamp'] = stamp
                else:
                    record.pop('herdr_429_stamp', None)
                record['due'] = max(record.get('due', 0), deadline)
                record['failure_at'] = max(record['failure_at'], at)
                self._save(connection, key, record)
            else:
                # A WAL commit may make the HTTP receipt visible on a later
                # poll. Keep the original stamp, attempt and remedy counter.
                server = server_floor if record.get('latest_stamp') == stamp else 0.0
            if server:
                if record.get('herdr_429_stamp') == stamp:
                    # A late native receipt supersedes the local fallback.
                    record.pop('herdr_429_stamp', None)
                    self._save(connection, key, record)
                for table in ('cooldowns', 'server_floors'):
                    connection.execute(f'INSERT INTO {table} VALUES (?, ?) ON CONFLICT(provider) '
                        'DO UPDATE SET until=excluded.until WHERE excluded.until > until', (provider, server))
            return {'identity': key, 'provider': provider, 'stamp': stamp,
                    'error_type': error_type, **({'herdr_429': True} if herdr_429 else {})}

    def check_server_floor(self, provider):
        """Read a committed server deadline without opening or consuming an episode."""
        if not isinstance(provider, str) or not provider.strip():
            return ProviderRetryDecision(True, 'provider_retry_ready')
        try:
            self.path.stat()
        except FileNotFoundError:
            return ProviderRetryDecision(True, 'provider_retry_ready')
        with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
            # Empty or pre-migration ledgers have no server deadlines yet.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='server_floors'").fetchone():
                row = db.execute('SELECT until FROM server_floors WHERE provider=?', (provider,)).fetchone()
                if row and math.isfinite(row[0]) and row[0] > 0 and self.clock() < row[0]:
                    return ProviderRetryDecision(False, 'provider_retry_server_floor', row[0])
        return ProviderRetryDecision(True, 'provider_retry_ready')

    def reserve(self, evidence, attempt):
        """Atomically consume one remedy and serialize same-provider attempts."""
        if not attempt:
            raise ValueError('missing delivery attempt')
        return self._admit(evidence, attempt)

    def ready(self, evidence, attempt=None):
        return self._admit(evidence, attempt, dry_run=True)

    def evaluate(self, evidence, attempt=None, *, reserve=False):
        """Return a decision from the same check that may reserve one remedy.

        A preview keeps the existing ready() fair-waiter lease but never
        consumes a remedy. Callers must use this result directly, not call
        reserve() a second time to obtain the reason for its first result.
        Unlike the legacy bool APIs, malformed evidence and ledger failures
        are represented as fail-closed decisions.
        """
        if (not isinstance(evidence, dict)
                or any(not isinstance(evidence.get(key), str) or not evidence[key]
                       for key in ('identity', 'provider', 'stamp'))
                or reserve and not attempt):
            return ProviderRetryDecision(False, 'provider_retry_evidence_missing')
        try:
            return self._admit_result(dict(evidence), attempt, dry_run=not reserve)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error):
            # A damaged JSON row is an unavailable ledger, not absent native
            # evidence. The transaction rolls back before this verdict exists.
            return ProviderRetryDecision(False, 'provider_retry_ledger_unavailable')

    def _admit(self, evidence, attempt, *, dry_run=False):
        return self._admit_result(evidence, attempt, dry_run=dry_run).allowed

    def _admit_result(self, evidence, attempt, *, dry_run=False):
        with self.transaction() as connection:
            row = connection.execute('SELECT record FROM episodes WHERE identity=?', (evidence['identity'],)).fetchone()
            if not row:
                return ProviderRetryDecision(False, 'provider_retry_evidence_missing')
            record = json.loads(row[0])
            self._pin_legacy_anchor(connection, evidence['identity'], record)
            self._pin_latest_failure(connection, evidence['identity'], record)
            now = self.clock()
            floor = connection.execute('SELECT until FROM server_floors WHERE provider=?', (evidence['provider'],)).fetchone()
            # Idempotency is only for the same in-flight operation (paste/Enter).
            if attempt and record.get('attempt') == attempt:
                if record.get('reserved_stamp') != evidence['stamp']:
                    return ProviderRetryDecision(False, 'provider_retry_attempt_mismatch')
                if floor and now < floor[0]:
                    return ProviderRetryDecision(False, 'provider_retry_server_floor', floor[0])
                return ProviderRetryDecision(True, 'provider_retry_same_attempt')
            cooldown = connection.execute('SELECT until FROM cooldowns WHERE provider=?', (evidence['provider'],)).fetchone()
            # Scope comes from durable observation, not a caller's type hint.
            session_cooldown = evidence['stamp'] in record.get('session_cooldowns', {})
            if evidence.get('error_type') == 'compaction_cooldown' and not session_cooldown:
                return ProviderRetryDecision(False, 'provider_retry_evidence_missing')
            sustained_rate_limit = evidence.get('error_type') in IMMEDIATE_RECOVERY
            if session_cooldown:
                sustained_rate_limit = False
            # Rate-limit recovery follows the original failure timestamp. Old
            # synthetic 15–900s due/cooldown values remain as historical data,
            # but cannot defer this policy. Server floors remain authoritative.
            local_429 = (evidence.get('herdr_429') is True and evidence.get('error_type') == 'rate_limit'
                         and record.get('herdr_429_stamp') == evidence['stamp'])
            streak = record.get('herdr_429_streak', 0) if local_429 else 0
            if sustained_rate_limit:
                delay = TRANSIENT_RECOVERY_DELAYS[min(streak - 1, 3)] if streak else RATE_LIMIT_RECOVERY_INTERVAL
                due = max(record['failure_at'], record.get('last_reserved_at', 0)) + delay
            else:
                due = record.get('due', float('inf'))
            if evidence['stamp'] not in record['seen']:
                return ProviderRetryDecision(False, 'provider_retry_evidence_missing')
            if record.get('reserved_stamp') == evidence['stamp']:
                return ProviderRetryDecision(False, 'provider_retry_failure_reserved')
            if record['latest_stamp'] != evidence['stamp']:
                return ProviderRetryDecision(False, 'provider_retry_superseded')
            if floor and now < floor[0]:
                return ProviderRetryDecision(False, 'provider_retry_server_floor', floor[0])
            if not sustained_rate_limit and cooldown and now < cooldown[0]:
                return ProviderRetryDecision(False, 'provider_retry_shared_slot', cooldown[0])
            if now < due:
                return ProviderRetryDecision(False, 'provider_retry_local_cooldown', due)
            if attempt is None or dry_run:
                return ProviderRetryDecision(True, 'provider_retry_ready')
            # Count distinct consumed failures only. Polls and same-attempt
            # revalidation never change this counter or move the deadline.
            if local_429:
                record['herdr_429_streak'] = min(streak + 1, len(TRANSIENT_RECOVERY_DELAYS))
            else:
                record.pop('herdr_429_streak', None)
            record['count'] += 1
            record['attempt'] = attempt
            record['reserved_stamp'] = evidence['stamp']
            record['last_reserved_at'] = now
            record['due'] = now + (RATE_LIMIT_RECOVERY_INTERVAL if sustained_rate_limit
                                   else TRANSIENT_RECOVERY_DELAYS[min(record['count'], 3)])
            self._save(connection, evidence['identity'], record)
            connection.execute('DELETE FROM waiters WHERE identity=?', (evidence['identity'],))
            return ProviderRetryDecision(True, 'provider_retry_reserved')

    def success(self, session, provider, *, at, completed_turn, last_agent_message, error):
        """Reset only on a later native completion containing an actual answer.

        Callers must bind this observation to the original live session. Empty
        task_complete, Working, user echoes, timers and ACKs are not success.
        """
        if not completed_turn or error or not isinstance(last_agent_message, str) or not last_agent_message.strip():
            return False
        if not math.isfinite(at):
            return False
        key = self.identity(session, provider)
        with self.transaction() as connection:
            row = connection.execute('SELECT record FROM episodes WHERE identity=?', (key,)).fetchone()
            if not row:
                return False
            record = json.loads(row[0])
            if at <= max(record['failure_at'], record['success_at']):
                return False
            self._save(connection, key, dict(count=0, failure_at=record['failure_at'], success_at=at, seen={}))
            # A successful session cannot cancel another session's cooldown.
            return True


def effective_error_type(message, *, classifier=None, gates=None, client='', model=''):
    """Local code first; only a gated UNKNOWN may use a cached JEV retry code."""
    local = structured_error_type(message)
    if local is not None or classifier is None or gates is None:
        return local
    return classifier.resolve(local, gates, client, model, message)


def _stat_pin(path):
    try:
        st = Path(path).lstat()
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
    except OSError:
        return None


def _response_floor(body, sid, tid, received):
    """Extract only wire deadlines from the native Responses HTTP debug event."""
    spans, sep, event = body.rpartition(': Request completed ')
    if (not sep or '\n' in body or '\r' in body
            or not spans.startswith('session_loop{thread_id=' + sid + '}:')
            or ':run_turn{conversation.id=' + sid + ' turn.id=' + tid + '}:' not in spans
            or not spans.endswith(':endpoint_session.stream_encoded_json_with{http.method=POST api.path="/responses"}')):
        return None
    for key, value in re.findall(r'(?:[ {])(thread_id|thread\.id|conversation\.id|turn_id|turn\.id)=("[^"]*"|[^ }]+)', spans):
        expected = tid if key in ('turn.id', 'turn_id') else sid
        if value not in (expected, '"' + expected + '"'):
            return None
    match = re.fullmatch(r'method=POST url=(\S+) status=429 Too Many Requests headers=(\{.*\}) version=HTTP/(?:1\.[01]|[23](?:\.0)?)', event)
    if not match:
        return None
    try:
        url = urlsplit(match[1])
        if (url.scheme not in {'https', 'http'} or not url.hostname or url.fragment
                or url.username is not None or url.password is not None
                or not url.path.endswith('/responses')):
            return None
        headers = json.loads(match[2], object_pairs_hook=list)
        floor = 0.0
        for name, value in headers:
            if not isinstance(value, str):
                return None
            if name.lower() != 'retry-after':
                continue
            value = value.strip(' \t')
            if re.fullmatch(r'[0-9]+', value):
                try:
                    deadline = received + int(value)
                except (OverflowError, ValueError):
                    continue
            elif re.fullmatch(r'[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT', value):
                try:
                    deadline = parsedate_to_datetime(value).timestamp()
                except (OverflowError, ValueError, TypeError):
                    continue
            else:
                continue
            if math.isfinite(deadline):
                floor = max(floor, deadline)
        return floor
    except (OverflowError, ValueError, TypeError, RecursionError):
        return None


def _response_statuses(error):
    """Collect all native HTTP failure fields, including app-server spellings."""
    codes = []
    for key in ('codex_error_info', 'codexErrorInfo'):
        info = error.get(key)
        if not isinstance(info, dict):
            continue
        for name in ('http_connection_failed', 'httpConnectionFailed',
                     'response_too_many_failed_attempts', 'responseTooManyFailedAttempts'):
            if name not in info:
                continue
            fields = info[name]
            if not isinstance(fields, dict):
                codes.append(None)
                continue
            codes.extend(fields[k] for k in ('http_status_code', 'httpStatusCode') if k in fields)
    return codes


def local_409_status_matches(error):
    """Check all supplied native and app-server status fields, including conflicts."""
    for info_key in ('codex_error_info', 'codexErrorInfo'):
        info = error.get(info_key)
        if not isinstance(info, dict):
            continue
        for name, detail in info.items():
            if not isinstance(detail, dict):
                if name in ('http_connection_failed', 'response_too_many_failed_attempts',
                            'httpConnectionFailed', 'responseTooManyFailedAttempts'):
                    return False
                continue
            for field in ('http_status_code', 'httpStatusCode'):
                if field in detail and (type(detail[field]) is not int or detail[field] != 409):
                    return False
    return True


def native_conflict_kind(error):
    """A stale Goal or an inner transport error cannot replace a native 409."""
    if not isinstance(error, dict):
        return None
    codes = _response_statuses(error)
    native = any(c in (409, '409') for c in codes)
    message = str(error.get('message') or '')
    compact = re.sub(r'\s+', '', message.lower())
    kind = conflict_kind(compact, native=native, message=message)
    if kind in BLOCKED:
        return kind
    if kind is not None and not local_409_status_matches(error):
        return 'provider_error_unknown'
    return kind


def native_rate_limit_kind(error):
    """Classify an original completion, never arbitrary text in the viewport."""
    if not isinstance(error, dict):
        return None
    message = str(error.get('message') or '')
    compact = re.sub(r'\s+', '', message.lower()).lstrip('■⚠└')
    statuses = _response_statuses(error)
    official = any(type(c) is int and c == 429 for c in statuses)
    structured = structured_error_type(message)
    exact = re.fullmatch(r'unexpectedstatus(?:code)?[:=]?429toomanyrequests'
                         r'(?:,requestid:[a-z0-9._:-]+)?', compact)
    if not exact and re.fullmatch(r'(?i)unexpected status 429 Too Many Requests\r?\nRetry-After: [0-9]{1,9}',
                                  message.strip()):
        exact = True
    # A short HTTP banner can still be accepted by the screen classifier.
    # Veto conflicts here, before None can fall through to that classifier.
    # Ignore unrelated digits in provider names, request IDs and URL ports.
    explicit = re.findall(
        r'(?:unexpectedstatus(?:code)?|unknownstatuscode|statuscode|http(?:/\d(?:\.\d)?)?|laststatus)'
        r'[:=]?([1-5]\d{2})(?!\d)', compact)
    if not (official or exact or structured == 'rate_limit' or '429' in explicit
            or '429' in compact and ('toomanyrequests' in compact or 'exceededretrylimit' in compact)):
        return None
    if structured in BLOCKED:
        return structured
    if blocker := native_failure_veto(error):
        return blocker
    if compact.startswith(('example:', 'documentation:', 'quoted:', 'sample:')):
        return 'provider_error_unknown'
    for code in ('401', '403', '413', '400'):
        if code in explicit:
            return 'http_' + code
    if any(code != '429' for code in explicit):
        return 'provider_error_unknown'
    for code in (401, 403, 413, 400):
        if any(type(c) is int and c == code for c in statuses):
            return 'http_' + str(code)
    if any(type(c) is not int or c != 429 for c in statuses):
        return 'provider_error_unknown'
    if official and structured not in (None, 'rate_limit'):
        return 'provider_error_unknown'
    return 'rate_limit' if official or exact or structured == 'rate_limit' else None


def _structured_429(turn):
    error = turn.get('error')
    return (turn.get('kind') == 'task_complete' and isinstance(error, dict)
            and bool(_response_statuses(error)) and native_rate_limit_kind(error) == 'rate_limit')


def _http_retry_probe(guard, process, turn, row, *, defer_clear=False):
    """Keep a known writer bound across rollovers, without storing log bodies."""
    key = (turn.get('session_id'), turn.get('turn_id'), turn.get('pid'),
           repr(turn.get('birth')), turn.get('at'))
    if not hasattr(guard, 'codex_http_pending'):
        guard.codex_http_pending = {}
    pending = guard.codex_http_pending
    detail = {}
    if row is not None:
        row['provider_http_receipt'] = detail
    floor = _native_429_floor(process, turn, detail=detail, known=key in pending)
    if defer_clear and (key in pending or floor or detail.get('writer_known')):
        # Do not forget an observed floor on a failed final identity check,
        # a failed ledger write or a rolling log. Release after observe().
        if key not in pending and len(pending) >= 8192:
            detail.update(reason='pending_capacity', attention_required=True)
            return None
        pending[key] = max(pending.get(key, 0.0), floor or 0.0)
        if floor is not None:
            floor = max(floor, pending[key])
        if detail.get('complete'):
            detail['_pending_key'] = key
    elif detail.get('writer_known') and not detail.get('complete'):
        if key not in pending and len(pending) >= 8192:
            # Never evict a pending turn to permit a new admission.
            detail.update(reason='pending_capacity', attention_required=True)
            return None
        pending[key] = True
    elif detail.get('complete'):
        pending.pop(key, None)
    return floor


def _native_429_floor(process, turn, *, detail=None, known=False):
    """Publish only bounded diagnostics. A missing writer cannot release a known wait."""
    if detail is None:
        detail = {}
    detail.update(reason='identity_unavailable', writer_known=known, complete=False,
                  attention_required=known)
    def unavailable(reason):
        detail.update(reason=reason, attention_required=detail['writer_known'])
        return None if detail['writer_known'] else 0.0
    if (not process or turn.get('kind') != 'task_complete' or not process.get('pid')
            or process.get('pid') != turn.get('pid') or not process.get('birth')
            or process['birth'] != turn.get('birth')):
        return unavailable('identity_unavailable')
    try:
        sid, tid, at = turn['session_id'], turn['turn_id'], turn['at']
        if (str(uuid.UUID(sid)) != sid or str(uuid.UUID(tid)) != tid
                or type(at) not in (int, float) or not math.isfinite(at) or at <= 0):
            return unavailable('identity_unavailable')
        home = Path(process['environment'].get('CODEX_HOME', str(Path.home() / '.codex')))
        rollout = Path(turn['transcript_path'])
        home_info = home.lstat()
        if (not home.is_absolute() or home.resolve(strict=True) != home
                or home_info.st_uid != os.getuid() or home_info.st_mode & 0o022
                or rollout.resolve(strict=True) != rollout or not rollout.is_relative_to(home / 'sessions')
                or not rollout.name.endswith('-' + sid + '.jsonl') or not rollout.is_file()):
            return unavailable('identity_unavailable')
        root = Path(process.get('sqlite_home', home))
        info = root.lstat()
        if (not root.is_absolute() or root.resolve(strict=True) != root
                or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022):
            return unavailable('identity_unavailable')
        db = root / 'logs_2.sqlite'
        def file_id(path):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or info.st_mode & 0o022):
                raise ValueError('untrusted native log')
            return info.st_dev, info.st_ino
        try:
            identity = file_id(db)
        except FileNotFoundError:
            return unavailable('log_missing')
        error = turn.get('error') or {}
        native_429 = _structured_429(turn)
        age = max(0, int(time.time() - at))
        detail.update(age_seconds=age)
        for suffix in ('-journal', '-wal', '-shm'):
            sidecar = root / (db.name + suffix)
            try:
                file_id(sidecar)
            except FileNotFoundError:
                pass
        # SQLite can create sidecars even for a read-only WAL connection.
        # Read committed WAL data only with both native sidecars present. A
        # clean checkpoint can be read immutably while its stat pin is stable.
        uri = db.as_uri() + '?mode=ro'
        closed_pin = None
        with db.open('rb') as source:
            if source.read(20)[18:20] == b'\x02\x02':
                wal, shm = (root / (db.name + suffix) for suffix in ('-wal', '-shm'))
                if not wal.exists() and not shm.exists():
                    closed_pin = _stat_pin(db)
                    uri += '&immutable=1'
                else:
                    file_id(wal)
                    file_id(shm)
        with closing(sqlite3.connect(uri, uri=True, timeout=.05)) as con:
            con.execute('PRAGMA query_only=ON')
            con.execute('PRAGMA trusted_schema=OFF')
            stop = time.monotonic() + .05
            steps = 0
            def scan_limit():
                nonlocal steps
                steps += 500
                return steps >= 80000 or time.monotonic() >= stop
            con.set_progress_handler(scan_limit, 500)
            con.execute('BEGIN')
            # A single read transaction sees one published log batch. The
            # native Turn error comes after that turn's final HTTP response.
            end_sec, end_ns = divmod(round(at * 1000) * 1000000 + 999999, 10**9)
            rows = con.execute("""
                SELECT ts, ts_nanos, target, substr(CAST(feedback_log_body AS BLOB), 1, 16385)
                FROM logs INDEXED BY idx_logs_thread_id_ts
                WHERE thread_id=? AND ts >= ? AND (ts, ts_nanos) <= (?, ?)
                    AND ((level='DEBUG' AND target='codex_http_client::client'
                          AND module_path=target AND file='http-client/src/client.rs')
                      OR (level='INFO' AND target='codex_core::session::turn'
                          AND module_path=target AND file='core/src/session/turn.rs'))
                ORDER BY ts DESC, ts_nanos DESC, id DESC LIMIT 257
                """, (sid, int(at) - 120, end_sec, end_ns))
            floor = 0.0
            terminal = False
            seen_http = False
            truncated = False
            for n, (sec, nanos, target_name, body) in enumerate(rows):
                if time.monotonic() >= stop:
                    return unavailable('scan_budget')
                if n == 256:
                    truncated = True
                    break
                if (type(sec) != int or type(nanos) != int or not 0 <= nanos < 10**9
                        or not isinstance(body, bytes) or len(body) > 16384):
                    continue
                received = sec + nanos / 10**9
                if at - 120 <= received <= at + .001:
                    try:
                        text = body.decode('utf-8')
                    except UnicodeDecodeError:
                        continue
                    if target_name == 'codex_core::session::turn':
                        terminal |= (text.startswith('session_loop{thread_id=' + sid + '}:')
                            and text.endswith(':run_turn{conversation.id=' + sid + ' turn.id=' + tid
                                              + '}: Turn error: ' + str(error.get('message', ''))))
                        continue
                    deadline = _response_floor(text, sid, tid, received)
                    if deadline is not None:
                        seen_http = True
                        if native_429:
                            detail['writer_known'] = True
                        floor = max(floor, deadline)
            wait = False
            reason = 'deadline_found' if floor else ('no_header' if seen_http else 'no_matching_http')
            if native_429 and not (terminal and not truncated):
                # Some older clients never emit HTTP DEBUG events. A genuine
                # HTTP source elsewhere in this same home establishes logging
                # capability only; it cannot contribute another turn's floor.
                recent_http = known or seen_http or con.execute("""
                    SELECT 1 FROM (SELECT level,target,module_path,file FROM logs
                        ORDER BY id DESC LIMIT 2048)
                    WHERE level='DEBUG' AND target='codex_http_client::client'
                      AND module_path=target AND file='http-client/src/client.rs' LIMIT 1
                    """).fetchone()
                # Allow an empty/new native log time for its first batch.
                # Only clients with no evidence of HTTP logging use the
                # bounded legacy fallback. Never expire a proven capability.
                detail['writer_known'] = bool(recent_http)
                if recent_http:
                    reason = 'scan_truncated' if truncated else 'turn_terminal_pending'
                    wait = floor <= time.time()
                elif time.time() < at + 30:
                    reason = 'logging_probe_pending'
                    wait = True
                else:
                    reason = 'no_http_logging_observed'
        if closed_pin is not None and (_stat_pin(db) != closed_pin or wal.exists() or shm.exists()):
            return unavailable('log_changed')
        if file_id(db) != identity:
            return unavailable('log_changed')
        detail.update(reason=reason, complete=terminal and not truncated,
                      attention_required=bool(wait and detail['writer_known'] and age >= 120))
        return None if wait else floor
    except sqlite3.Error as exc:
        return unavailable('scan_budget' if getattr(exc, 'sqlite_errorcode', None) == 9 else 'sqlite_unavailable')
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError, OSError, RuntimeError):
        return unavailable('log_unavailable')


def _cmux_source(owner, target, turn):
    """Get a locator, never a send permission. Guarded slots have a relay clock."""
    if turn.get('native_evidence'):
        return turn['native_evidence']['path'], False
    if turn.get('transcript_path'):
        return turn['transcript_path'], False
    config = getattr(owner.codex_queue_recovery, 'guard_config_path', None)
    if config is not None:
        from ccc_batch_guard import binding
        slot = binding(config, target, verify=True)
        if slot and slot.get('transcript'):
            if (any(slot.get(k) != turn.get(k) for k in
                    ('pid', 'process_start', 'session_id', 'turn_id', 'kind', 'at'))
                    or slot.get('turn_error') != turn.get('error')
                    or slot.get('birth') != turn.get('birth')):
                raise ValueError('batch turn changed')
            return slot['transcript'], True
    return None, False


def _cmux_binding(target, turn, path, batch):
    """Authenticate the foreground, original writer, rollout and local log root."""
    import ccc_codex_goal as goal
    import ccc_codex_queue as native
    import ccc_guard_scope as scope
    sid, pid = turn['session_id'], turn['pid']
    proc = scope.process(pid)
    birth = scope.birth(pid, codex=True)
    if (not proc or not birth or proc['pid'] != pid or proc['birth'] != birth
            or proc['surface_id'] != target['surface_id']
            or proc['environment_workspace_id'] != target['workspace_id']
            or birth != turn['birth'] or abs(birth[0] + birth[1] / 1e6 - turn['process_start']) >= 1
            or str(uuid.UUID(sid)) != sid or str(uuid.UUID(turn['turn_id'])) != turn['turn_id']):
        raise ValueError('foreground changed')
    path = Path(path)
    if (not path.is_absolute() or path.resolve(strict=True) != path
            or not path.name.endswith('-' + sid + '.jsonl')):
        raise ValueError('rollout path changed')
    writer, generation = pid, birth
    if turn.get('shared_writer'):
        from ccc_shared_codex_turn import binding_for_turn
        proof = binding_for_turn(target, turn)
        if not proof or Path(proof['path']) != path:
            raise ValueError('shared writer changed')
        writer, generation = proof['writer_pid'], proof['writer_birth']
    if turn.get('writer'):
        actual = turn['writer']
        if turn.get('native_evidence') and actual['pid'] != pid:
            from ccc_shared_codex_turn import binding, valid
            proof, _ = binding(target, pid, str(next(parent for parent in path.parents if parent.name == 'sessions')))
            if (not proof or not valid(target, proof) or Path(proof['path']) != path
                    or proof['session_id'] != sid):
                raise ValueError('shared goal changed')
            writer, generation = proof['writer_pid'], proof['writer_birth']
        if (writer, generation) != (actual['pid'], actual['birth']):
            raise ValueError('goal writer changed')
    if scope.birth(writer, codex=True) != generation:
        raise ValueError('writer generation changed')
    files = (goal.writer_files(writer) if hasattr(goal, 'writer_files') else
             native.process_writable_files(writer, identities=True))
    lock, = [p for p in files if p.parent.name == 'thread-writer-locks' and p.name == sid + '.lock']
    home = lock.parent.parent
    if (lock.resolve(strict=True) != lock or not lock.is_file() or not goal.linked(lock, files[lock])
            or not path.is_relative_to(home / 'sessions') or not path.is_file()
            or (path in files and not goal.linked(path, files[path]))):
        raise ValueError('writer lock or rollout changed')
    if turn.get('writer') and turn['writer']['lock'] != {'path': str(lock), **files[lock]}:
        raise ValueError('goal writer lock changed')
    logs = [p for p in files if p.name == 'logs_2.sqlite']
    if batch and proc.get('backend'):
        # The verified slot runs a local app-server with a per-slot database.
        # Never relax the ordinary client's remote/backend rejection.
        args, env = scope.arguments(writer)
        if (proc.get('remote') or env.get('CCC_GUARD_BACKEND') != '1'
                or list(args[1:4]) != ['app-server', '--listen', 'stdio://']
                or scope.birth(writer, codex=True) != generation or len(logs) != 1):
            raise ValueError('missing local batch writer')
        root = logs[0].parent
        # Our relay passes one JSON-quoted -c override. Require the claimed
        # path to be the same directory as the unique open log file.
        if hasattr(goal, '_sqlite_home_overrides'):
            values = goal._sqlite_home_overrides(list(args))
        else:
            values = [x.partition('=')[2] for x in args[4:] if 'sqlite_home' in x]
        if (values and (len(values) != 1 or json.loads(values[0]) != str(root))
                or scope.arguments(writer) != (args, env)):
            raise ValueError('batch log root changed')
        pin = (tuple(args), root.stat().st_dev, root.stat().st_ino)
    elif hasattr(goal, '_db_root'):
        root = goal._db_root(writer, lock)
        pin = goal._root_pin(writer, root)
    else:
        # Older standalone watchers have no argv parser. Only accept one
        # database held open by this writer, or the verified writer-lock home.
        root = logs[0].parent if logs else home
        pin = (root.stat().st_dev, root.stat().st_ino)
    if logs and (logs != [root / 'logs_2.sqlite'] or not goal.linked(logs[0], files[logs[0]])):
        raise ValueError('writer log changed')
    snap = native.task_snapshot(path, sid)
    # The app-server serializes error metadata in camelCase. The on-disk
    # task_complete remains authoritative for both the clock and HTTP code.
    error = turn['error']
    matches = bool(snap and snap['error'] == error)
    if batch and _structured_429(snap or {}) and isinstance(error, dict):
        matches |= (_structured_429(turn)
                    and error.get('message') == snap['error'].get('message'))
    if (not snap or snap['kind'] != 'task_complete' or snap['turn_id'] != turn['turn_id']
            or not matches or not math.isfinite(snap['at'])
            or snap['at'] < birth[0] + birth[1] / 1e6
            or (turn.get('model_provider') and snap.get('model_provider')
                and turn['model_provider'] != snap['model_provider'])):
        raise ValueError('native failure changed')
    if turn.get('native_evidence'):
        proof = turn['native_evidence']
        if snap != proof['snapshot'] or not goal.linked(path, proof['identity']):
            raise ValueError('goal failure changed')
    elif not batch and (turn.get('at') != snap['at'] or turn.get('signature') != snap['signature']):
        raise ValueError('rollout changed')
    current = dict(turn, **snap, transcript_path=str(path))
    if current.get('standalone_primary'):
        from ccc_standalone_primary import valid_turn
        if not valid_turn(target, current):
            raise ValueError('standalone selection changed')
    source = dict(pid=pid, birth=birth, environment={'CODEX_HOME': str(home)}, sqlite_home=root)
    return source, current, (writer, generation, files[lock], _stat_pin(path), pin, files.get(root / 'logs_2.sqlite'))


def cmux_http_retry(owner, target, turn):
    """Return (absolute floor or hold, structured 429, bounded diagnostics)."""
    try:
        locator, batch = _cmux_source(owner, target, turn)
        identity = (turn.get('session_id'), turn.get('turn_id'))
        pending = getattr(owner, 'codex_http_pending', {})
        if not locator or not turn.get('birth'):
            if any(k[:2] == identity for k in list(pending)):
                return None, False, {'reason': 'pending_binding_missing'}
            return 0.0, False, {'reason': 'no_native_locator'}
        source, current, pin = _cmux_binding(target, turn, locator, batch)
        key = (*identity, current['pid'], repr(current['birth']), current['at'])
        if any(k[:2] == identity and k != key for k in list(pending)):
            return None, False, {'reason': 'pending_generation_changed'}
        row = {}
        floor = _http_retry_probe(owner, source, current, row, defer_clear=True)
        detail = row['provider_http_receipt']
        if (detail['reason'] in {'identity_unavailable', 'log_unavailable', 'log_changed',
                                 'sqlite_unavailable', 'scan_budget'}
                or _cmux_source(owner, target, turn) != (locator, batch)
                or _cmux_binding(target, turn, locator, batch) != (source, current, pin)):
            return None, False, detail
        latest = (owner._current_blocked_goal(target) if turn.get('kind') == 'goal_blocked'
                  else owner.codex_queue_recovery.current_turn(target))
        if latest != turn:
            raise ValueError('current turn changed')
        detail['failure_at'] = current['at']
        if current.get('model_provider'):
            detail['model_provider'] = current['model_provider']
        return floor, _structured_429(current), detail
    except (ImportError, OSError, RuntimeError, KeyError, TypeError, ValueError, AttributeError,
            OverflowError, StopIteration, sqlite3.Error):
        return None, False, {'reason': 'native_binding_changed', 'attention_required': True}


def cmux_http_observed(owner, detail):
    """Call only after successful durable observation of a rechecked receipt."""
    key = detail.get('_pending_key')
    if key is not None:
        owner.codex_http_pending.pop(key, None)
