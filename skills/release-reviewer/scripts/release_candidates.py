"""Conservative review prompts from the captured release diff. Never save source values."""
from __future__ import annotations

import codecs
import re

CONFIG = re.compile(r"(?i)(?:^|/)(?:\.env(?:\..*)?|appsettings[^/]*\.json|[^/]+\.(?:jsonc?|ya?ml|config|ini|toml|properties|conf))$")
HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
REGISTRY = re.compile(r"\bROUTES?\b", re.I)
METHOD = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE)\b", re.I)
RULES = [
    ("api", "route", r"\b(?:Map(?:Get|Post|Put|Delete|Patch|Methods)|Http(?:Get|Post|Put|Delete|Patch)|Route|RequestMapping|(?:Get|Post|Put|Delete|Patch)Mapping)\b|(?:@\w+\.|router\.|app\.)(?:get|post|put|patch|delete|route)\s*\(|^\s*/[^ ]*:\s*$"),
    ("config", "binding", r"\b(?:getenv|GetEnvironmentVariable|GetSection|GetConnectionString)\s*\(|\b(?:configuration|process\.env|settings)\s*[\[.]"),
    ("db", "table", r"\b(?:CREATE\s+(?:TEMPORARY\s+)?TABLE|CreateTable|create_table)\b"),
    ("db", "compatibility", r"\b(?:ALTER\s+(?:TABLE|COLUMN)|DROP\s+(?:TABLE|COLUMN)|RENAME\s+(?:COLUMN|TABLE)|MODIFY\s+COLUMN|SET\s+NOT\s+NULL|CREATE\s+UNIQUE\s+INDEX|DropColumn|DropTable|AlterColumn|RenameColumn|RenameTable|drop_column|alter_column|drop_table|IsUnique)\b"),
    ("redis", "cache", r"\b(?:Redis\w*|ConnectionMultiplexer|StackExchange\.Redis|StringSetAsync|StringGetAsync)\b"),
    ("kafka", "event", r"\b(?:Kafka\w*|ProduceAsync|ConsumerBuilder|ProducerBuilder|TopicPartition)\b"),
    ("schedule", "job", r"\b(?:Cron(?:Expression|Job)?|BackgroundService|RecurringJob|AddHostedService|IHostedService|ScheduleJob)\b"),
    ("external", "client", r"\b(?:HttpClient|AddHttpClient|FtpWebRequest|SftpClient|FtpClient|https?://|s?ftp://)"),
]
RULES = [(kind, rule, re.compile(pattern, re.I)) for kind, rule, pattern in RULES]
LABELS = {"route": "API 路由", "binding": "設定讀取", "config-file": "設定檔", "table": "資料表",
          "compatibility": "資料庫相容性與回滾", "cache": "快取", "event": "事件",
          "job": "排程", "client": "外部服務"}
DISPOSITIONS = {"new": "正式新增或變更", "existing": "既有", "moved": "等價搬移",
                "test": "測試用途", "not-reviewed": "必要待查", "untriaged": "尚未分類"}


def _registry_route(text):
    # Every later registry token has a shorter suffix. Search only the first.
    token = REGISTRY.search(text)
    return token is not None and METHOD.search(text, token.end()) is not None


def _path(raw):
    value = raw.partition(b"\t")[0]
    if value.startswith(b'"') and value.endswith(b'"'):
        try:
            value = codecs.escape_decode(value[1:-1])[0]
        except ValueError:
            return None
    return value.decode("utf-8", "replace")


def scan(changes, patch):
    """Locate the first match per rule and hunk. Only known final paths are eligible."""
    paths = {c["path"] for c in changes if not c.get("binary") and not c["status"].startswith("D")}
    found = []

    def add(path, line, kind, rule):
        found.append({"id": f"Q-{len(found)+1:03}", "path": path, "line": line, "kind": kind, "rule": rule})

    for path in sorted(paths):
        if CONFIG.search(path):
            add(path, None, "config", "config-file")
    path, line = None, None
    for raw in patch:
        if raw.startswith(b"diff --git "):
            path, line = None, None
        elif line is None and raw.startswith(b"+++ "):
            value = _path(raw[4:].rstrip(b"\r\n"))
            # The frozen release.patch always uses an explicit b/ destination prefix.
            if value and value.startswith("b/") and value[2:] in paths:
                path = value[2:]
        elif path:
            match = HUNK.match(raw)
            if match:
                line = int(match[1])
                seen = set()
            elif line is not None and raw.startswith((b"+", b" ")):
                if raw.startswith(b"+"):
                    text = raw[1:].decode("utf-8", "replace").strip()
                    if not text.startswith(("//", "#", "--", "/*", "*")):
                        for kind, rule, pattern in RULES:
                            if rule not in seen and (pattern.search(text)
                                                     or (rule == "route" and _registry_route(text))):
                                add(path, line, kind, rule)
                                seen.add(rule)
                line += 1
    return found


def review(draft, manifest, error):
    candidates = {item["id"]: item for item in manifest.get("release_candidates", [])}
    rows = draft.get("candidate_reviews", [])
    if not isinstance(rows, list):
        error("candidate_reviews", "/candidate_reviews", "候選判斷必須是陣列。")
        rows = []
    decisions = {}
    for i, row in enumerate(rows):
        at = f"/candidate_reviews/{i}"
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or key not in candidates or key in decisions:
            error("candidate_id", at + "/id", "候選編號重複或不在固定清單。")
            continue
        status, reason = row.get("status"), row.get("reason", "")
        if not isinstance(status, str) or status not in DISPOSITIONS:
            error("candidate_status", at + "/status", "候選判斷無效。")
        elif not isinstance(reason, str) or (status != "untriaged" and not reason.strip()):
            error("candidate_reason", at + "/reason", "請說明候選判斷或待查原因。")
        else:
            decisions[key] = {"status": status, "reason": reason.strip()}
    return [{**c, **decisions.get(key, {"status": "untriaged", "reason": ""})}
            for key, c in candidates.items()]


def gaps(rows):
    return [f"{r['id']} {r['path']} {LABELS[r['rule']]}：{r['reason']}" for r in rows if r["status"] == "not-reviewed"]
