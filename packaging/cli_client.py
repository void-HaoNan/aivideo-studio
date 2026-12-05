# -*- coding: utf-8 -*-
"""本机命令行客户端基础设施：服务发现、访问令牌、HTTP/SSE 与文件传输。

只使用标准库。令牌只从环境变量或数据目录文件读取；任何日志与异常文本都
不包含令牌值。服务地址默认取 ``DATA_DIR/runtime.json``，可用 ``--base-url``
显式覆盖。
"""
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit, urlunsplit

APP_NAME = "AIVideoStudio"
ENV_DATA_DIR = "AIVIDEO_DATA_DIR"
ENV_APP_TOKEN = "AIVIDEO_APP_TOKEN"
ENV_BASE_URL = "AIVIDEO_BASE_URL"
RUNTIME_NAME = "runtime.json"
APP_TOKEN_FILENAME = "app_token"
TOKEN_HEADER = "X-App-Token"
DEFAULT_TIMEOUT = 60.0
USER_AGENT = "aivideo-cli/1.0"
SKILL_NAME = "aivideo-studio"
SKILL_DIRNAME = "skill"
AGENT_SKILLS_DIR = (".agents", "skills")
LOOPBACK_HOSTS = frozenset(("127.0.0.1", "localhost", "::1"))

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CliError(Exception):
    """命令行可读错误；exit_code 供入口映射进程退出码。"""

    exit_code = 1


class UsageError(CliError):
    exit_code = 2


class DiscoveryError(CliError):
    exit_code = 3


class TransportError(CliError):
    exit_code = 3


class ApiError(CliError):
    exit_code = 1

    def __init__(self, status, detail, payload=None):
        super().__init__(detail)
        self.status = int(status)
        self.detail = detail or ("HTTP %s" % status)
        self.payload = payload


def _environ(env=None):
    return os.environ if env is None else env


def _is_frozen():
    return bool(getattr(sys, "frozen", False))


def _expand(path):
    return os.path.abspath(os.path.expanduser(str(path)))


def _dedupe(items):
    seen = set()
    out = []
    for item in items:
        key = os.path.normcase(os.path.abspath(item))
        if key in seen:
            continue
        seen.add(key)
        out.append(os.path.abspath(item))
    return out


def data_search_dirs(env=None, frozen=None, platform=None, repo_root=None,
                     data_dir=None):
    """按优先级返回候选数据目录。

    与 ``runtime_paths`` 一致：AIVIDEO_DATA_DIR 优先；冻结版用
    ``%LOCALAPPDATA%\\AIVideoStudio``，源码版用仓库根。冻结包额外探测 exe
    所在目录，兼容绿色版把 data/ 放在程序旁边。
    """
    env = _environ(env)
    if data_dir:
        return [_expand(data_dir)]
    override = (env.get(ENV_DATA_DIR) or "").strip()
    if override:
        return [_expand(override)]
    if frozen is None:
        frozen = _is_frozen()
    if frozen:
        platform = platform or sys.platform
        if platform == "win32":
            base = (env.get("LOCALAPPDATA") or "").strip()
            if not base:
                home = (env.get("USERPROFILE") or env.get("HOME")
                        or os.path.expanduser("~"))
                base = os.path.join(home, "AppData", "Local")
            primary = os.path.join(base, APP_NAME)
        else:
            home = env.get("HOME") or os.path.expanduser("~")
            primary = os.path.join(home, ".local", "share", "ai-video-studio")
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        return _dedupe([primary, exe_dir, os.path.join(exe_dir, "data")])
    repo = _expand(repo_root or _REPO_ROOT)
    return _dedupe([repo, os.path.join(repo, "data")])


def default_data_dir(env=None, frozen=None, platform=None, repo_root=None,
                     data_dir=None):
    return data_search_dirs(env=env, frozen=frozen, platform=platform,
                            repo_root=repo_root, data_dir=data_dir)[0]


def runtime_candidates(env=None, frozen=None, platform=None, repo_root=None,
                       data_dir=None):
    return [os.path.join(directory, RUNTIME_NAME)
            for directory in data_search_dirs(
                env=env, frozen=frozen, platform=platform,
                repo_root=repo_root, data_dir=data_dir)]


def default_skill_dir(env=None):
    """Agent 用户级技能目录下的目标路径（Kimi Code 扫描 ~/.agents/skills）。"""
    env = _environ(env)
    home = (env.get("USERPROFILE") or env.get("HOME")
            or os.path.expanduser("~")).strip()
    return os.path.join(_expand(home), *AGENT_SKILLS_DIR, SKILL_NAME)


def skill_source_dirs(env=None, frozen=None, repo_root=None, executable=None):
    """内置 skill 目录候选：源码态在仓库根，冻结态优先 exe 旁。

    PyInstaller onedir 会把 datas 放进 ``_internal``（即 ``sys._MEIPASS``），
    因此冻结态额外探测该目录；调用方按顺序取第一个含 SKILL.md 的候选。
    """
    if frozen is None:
        frozen = _is_frozen()
    roots = []
    if frozen:
        exe = executable or sys.executable
        exe_dir = os.path.dirname(os.path.abspath(exe))
        roots.append(os.path.join(exe_dir, SKILL_DIRNAME))
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            roots.append(os.path.join(os.path.abspath(meipass), SKILL_DIRNAME))
    else:
        roots.append(os.path.join(_expand(repo_root or _REPO_ROOT),
                                  SKILL_DIRNAME))
    return _dedupe([os.path.join(root, SKILL_NAME) for root in roots])


def token_candidates(env=None, frozen=None, platform=None, repo_root=None,
                     data_dir=None):
    paths = []
    for directory in data_search_dirs(
            env=env, frozen=frozen, platform=platform,
            repo_root=repo_root, data_dir=data_dir):
        paths.append(os.path.join(directory, "data", APP_TOKEN_FILENAME))
        paths.append(os.path.join(directory, APP_TOKEN_FILENAME))
    return _dedupe(paths)


def load_runtime_file(path):
    """读取单个 runtime.json；返回 (payload, reason)。"""
    try:
        with open(path, encoding="utf-8-sig") as file:
            payload = json.load(file)
    except FileNotFoundError:
        return None, "missing"
    except (OSError, UnicodeDecodeError):
        return None, "unreadable"
    except ValueError:
        return None, "invalid"
    if not isinstance(payload, dict):
        return None, "invalid"
    return payload, ""


def read_runtime(path=None, env=None, data_dir=None):
    """读取 runtime.json；显式 path 优先，否则按数据目录候选顺序查找。"""
    if path:
        payload, _reason = load_runtime_file(path)
        return payload
    for candidate in runtime_candidates(env=env, data_dir=data_dir):
        payload, _reason = load_runtime_file(candidate)
        if payload is not None:
            return payload
    return None


def is_loopback_host(host):
    host = (host or "").strip().lower().strip("[]")
    return host in LOOPBACK_HOSTS


def validate_base_url(url, allow_remote=False):
    """规范化 http(s) 地址；默认拒绝非回环主机，避免令牌发往外部。"""
    value = (url or "").strip()
    if not value:
        raise DiscoveryError("服务地址为空")
    if "://" not in value:
        value = "http://" + value
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise DiscoveryError("服务地址格式无效：%s" % value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DiscoveryError("服务地址必须是 http(s)：%s" % value)
    if parts.username or parts.password:
        raise DiscoveryError("服务地址不能包含用户名或密码")
    if port is not None and not 0 < port < 65536:
        raise DiscoveryError("服务端口无效：%s" % value)
    if not allow_remote and not is_loopback_host(parts.hostname):
        raise DiscoveryError("服务地址必须是本机回环地址：%s" % value)
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def base_url_from_runtime(payload):
    """从 runtime.json 取回环地址；缺 url 时用 port 拼 127.0.0.1。"""
    if not isinstance(payload, dict):
        raise DiscoveryError("runtime.json 内容无效")
    url = str(payload.get("url") or "").strip()
    if url:
        return validate_base_url(url)
    try:
        port = int(payload.get("port"))
    except (TypeError, ValueError):
        raise DiscoveryError("runtime.json 缺少有效的 url/port")
    if not 0 < port < 65536:
        raise DiscoveryError("runtime.json 端口无效")
    return "http://127.0.0.1:%d" % port


def discover_base_url(explicit=None, env=None, data_dir=None, runtime_path=None):
    """确定服务地址：显式参数 > AIVIDEO_BASE_URL > runtime.json。"""
    env = _environ(env)
    if explicit:
        return validate_base_url(explicit, allow_remote=True)
    env_url = (env.get(ENV_BASE_URL) or "").strip()
    if env_url:
        return validate_base_url(env_url, allow_remote=True)
    candidates = ([runtime_path] if runtime_path
                  else runtime_candidates(env=env, data_dir=data_dir))
    reasons = []
    for candidate in candidates:
        payload, reason = load_runtime_file(candidate)
        if payload is not None:
            return base_url_from_runtime(payload)
        if reason != "missing":
            reasons.append("%s (%s)" % (candidate, reason))
    detail = ("；".join(reasons) if reasons else
              "未找到 %s" % (candidates[0] if candidates else RUNTIME_NAME))
    raise DiscoveryError(
        "未发现运行中的服务：%s。请先启动「视频信息提取台」，"
        "或用 --base-url 指定地址。" % detail)


def read_token(env=None, data_dir=None):
    """读取本机访问令牌：环境变量优先，其次数据目录文件；运行时读取不缓存。"""
    env = _environ(env)
    token = (env.get(ENV_APP_TOKEN) or "").strip()
    if token:
        return token
    for path in token_candidates(env=env, data_dir=data_dir):
        try:
            with open(path, encoding="utf-8-sig") as file:
                value = file.read(4096).strip()
        except (OSError, UnicodeDecodeError):
            continue
        if value:
            return value
    return ""


def _redact(text, token):
    text = str(text)
    if token:
        text = text.replace(token, "***")
    return text


class Client:
    """带访问令牌与 JSON/SSE/文件传输的本机 HTTP 客户端。"""

    def __init__(self, base_url, token="", timeout=DEFAULT_TIMEOUT,
                 verbose=False, log=None, opener=None):
        self.base_url = validate_base_url(base_url, allow_remote=True)
        self.token = (token or "").strip()
        self.timeout = None if timeout is None else float(timeout)
        self.verbose = bool(verbose)
        self.log = log if log is not None else sys.stderr
        self._opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({})).open

    def redact(self, text):
        return _redact(text, self.token)

    def _log(self, message):
        if self.verbose:
            self.log.write(self.redact(message) + "\n")
            self.log.flush()

    def _url(self, path, params=None):
        path = str(path or "")
        if not path.startswith("/"):
            path = "/" + path
        url = self.base_url + path
        if params:
            pairs = []
            for key, value in params.items():
                if value is None:
                    continue
                if isinstance(value, (list, tuple)):
                    for item in value:
                        pairs.append((key, item))
                else:
                    pairs.append((key, value))
            if pairs:
                url += "?" + urlencode(pairs, doseq=True)
        return url

    def _headers(self, content_type=None):
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if content_type:
            headers["Content-Type"] = content_type
        host = urlsplit(self.base_url).hostname
        if self.token and is_loopback_host(host):
            headers[TOKEN_HEADER] = self.token
        return headers

    def redact_obj(self, value):
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {key: self.redact_obj(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.redact_obj(item) for item in value]
        return value

    def _timeout(self):
        return self.timeout if self.timeout and self.timeout > 0 else None

    def _describe(self, method, path, params=None):
        url = self._url(path, params)
        prefix = self.base_url.rstrip("/")
        shown = url[len(prefix):] if url.startswith(prefix) else url
        return "%s %s" % (method.upper(), shown)

    def _execute(self, request, description):
        self._log("> " + description)
        try:
            response = self._opener(request, timeout=self._timeout())
        except urllib.error.HTTPError as exc:
            payload = None
            raw = b""
            try:
                raw = exc.read(1024 * 1024)
            except Exception:
                pass
            if raw:
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    payload = None
            detail = ""
            if isinstance(payload, dict):
                detail = payload.get("detail") or payload.get("error") or ""
            if not detail:
                detail = raw.decode("utf-8", "replace").strip()[:500] \
                    if raw else str(exc.reason or "")
            self._log("< %s" % exc.code)
            if payload is not None:
                payload = self.redact_obj(payload)
            raise ApiError(exc.code, self.redact(detail) or "HTTP %s" % exc.code,
                           payload)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            self._log("< 连接失败")
            raise TransportError("无法连接 %s：%s" % (
                self.base_url, self.redact(str(reason))))
        status = getattr(response, "status", None)
        if status is None:
            try:
                status = response.getcode()
            except Exception:
                status = 0
        self._log("< %s" % status)
        return response

    def _request_object(self, method, path, body=None, params=None,
                        headers=None):
        data = None
        request_headers = self._headers(
            "application/json; charset=utf-8" if body is not None else None)
        if headers:
            request_headers.update(headers)
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        return urllib.request.Request(
            self._url(path, params), data=data, headers=request_headers,
            method=method.upper())

    def request_bytes(self, method, path, body=None, params=None, headers=None):
        """执行请求并返回 (status, headers, body_bytes)。"""
        request = self._request_object(method, path, body, params, headers)
        response = self._execute(
            request, self._describe(method, path, params))
        try:
            status = getattr(response, "status", None) or response.getcode()
            response_headers = {}
            try:
                response_headers = {key.lower(): value
                                    for key, value in response.headers.items()}
            except Exception:
                pass
            data = response.read()
        except (TimeoutError, OSError) as exc:
            raise TransportError("读取响应失败：%s" % self.redact(str(exc)))
        finally:
            try:
                response.close()
            except Exception:
                pass
        return int(status or 0), response_headers, data or b""

    def request(self, method, path, body=None, params=None, headers=None):
        """返回解析后的 JSON；非 JSON 响应返回文本。"""
        _status, _headers, data = self.request_bytes(
            method, path, body=body, params=params, headers=headers)
        if not data:
            return None
        text = data.decode("utf-8", "replace")
        try:
            return json.loads(text)
        except ValueError:
            return text

    def json(self, method, path, body=None, params=None, headers=None):
        _status, _headers, data = self.request_bytes(
            method, path, body=body, params=params, headers=headers)
        if not data:
            return None
        try:
            return json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise CliError("服务返回的不是有效 JSON")

    def download(self, path, output, params=None, headers=None):
        """流式下载到文件；返回路径、字节数与 Content-Type。"""
        request = self._request_object(
            "GET", path, params=params, headers=headers)
        response = self._execute(request, self._describe("GET", path, params))
        try:
            file = open(output, "wb")
        except OSError as exc:
            try:
                response.close()
            except Exception:
                pass
            raise CliError("无法写入文件 %s：%s" % (output, exc))
        total = 0
        try:
            status = getattr(response, "status", None) or response.getcode()
            content_type = ""
            try:
                content_type = response.headers.get("Content-Type") or ""
            except Exception:
                pass
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                file.write(chunk)
                total += len(chunk)
        except (TimeoutError, OSError) as exc:
            raise TransportError("下载失败：%s" % self.redact(str(exc)))
        finally:
            try:
                file.close()
            except Exception:
                pass
            try:
                response.close()
            except Exception:
                pass
        return {"path": os.path.abspath(output), "bytes": total,
                "content_type": content_type, "status": int(status or 0)}

    def upload(self, path, file_path, filename=None):
        """以流式请求体上传单个文件，filename 作为查询参数。"""
        file_path = os.path.abspath(file_path)
        filename = filename or os.path.basename(file_path)
        try:
            size = os.path.getsize(file_path)
            file = open(file_path, "rb")
        except OSError as exc:
            raise CliError("读取上传文件失败：%s" % exc)
        headers = self._headers("application/octet-stream")
        headers["Content-Length"] = str(size)
        url = self._url(path, {"filename": filename})
        try:
            request = urllib.request.Request(
                url, data=file, headers=headers, method="POST")
            response = self._execute(
                request, "POST %s（%s，%d 字节）" % (path, filename, size))
            try:
                raw = response.read()
            except (TimeoutError, OSError) as exc:
                raise TransportError("读取响应失败：%s" % self.redact(str(exc)))
            finally:
                try:
                    response.close()
                except Exception:
                    pass
        finally:
            try:
                file.close()
            except Exception:
                pass
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return raw.decode("utf-8", "replace")

    def iter_sse(self, path, params=None, headers=None, method="GET", body=None):
        """按事件迭代 SSE；每项为 {"event", "id", "data"}。"""
        request_headers = {"Accept": "text/event-stream"}
        request_headers.update(headers or {})
        request = self._request_object(
            method, path, body=body, params=params, headers=request_headers)
        response = self._execute(
            request, self._describe(method, path, params))
        try:
            content_type = ""
            try:
                content_type = response.headers.get("Content-Type") or ""
            except Exception:
                pass
            if content_type and "text/event-stream" not in content_type.lower():
                try:
                    raw = response.read()
                except (TimeoutError, OSError) as exc:
                    raise TransportError("读取响应失败：%s" % self.redact(str(exc)))
                text = raw.decode("utf-8", "replace") if raw else ""
                try:
                    data = json.loads(text) if text else None
                except ValueError:
                    data = text
                yield {"event": "result", "id": None, "data": data}
                return
            event = None
            event_id = None
            data_lines = []
            for raw_line in response:
                line = raw_line.decode("utf-8", "replace")
                if line.endswith("\n"):
                    line = line[:-1]
                if line.endswith("\r"):
                    line = line[:-1]
                if line == "":
                    if event is not None or event_id is not None or data_lines:
                        yield _sse_event(event, event_id, data_lines)
                    event = None
                    event_id = None
                    data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                field, _sep, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    event = value
                elif field == "id":
                    event_id = value
                elif field == "data":
                    data_lines.append(value)
            if event is not None or event_id is not None or data_lines:
                yield _sse_event(event, event_id, data_lines)
        except (TimeoutError, OSError) as exc:
            raise TransportError("事件流中断：%s" % self.redact(str(exc)))
        finally:
            try:
                response.close()
            except Exception:
                pass


def _sse_event(event, event_id, data_lines):
    text = "\n".join(data_lines)
    try:
        data = json.loads(text) if text else None
    except ValueError:
        data = text
    return {"event": event or "message", "id": event_id, "data": data}
