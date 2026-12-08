# -*- coding: utf-8 -*-
"""
meta_enrich.py - 비어 있는 도서 메타데이터(ISBN/출판사/출간일/소개/표지)를 카카오 책 검색으로
백그라운드에서 천천히 채운다.

- 일반 도서·소설 라이브러리만 (만화/웹툰 제외), 삭제되지 않았고 metadata_locked가 아닌 책.
- 제목(정리한 것)이 정확히 같고, 작가가 있으면 작가도 맞을 때만 적용한다. 애매하면 건너뛴다.
- 빈 칸만 채운다. 이미 값이 있는 칸은 절대 덮어쓰지 않는다.
- 하루 호출 한도(기본 20,000)를 지키고, 결과를 플러그인 테이블에 기록해 같은 책을 다시 묻지 않는다
  (못 찾은 책은 30일 뒤 재시도).
- 카카오 REST 키는 관리자가 설정 화면에서 직접 입력한다. 다른 플러그인(author_alerts)도 이 키를 쓴다.
"""
import fcntl
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from plugins.metadata.base import BaseMetadataProvider

TABLE = "plugin_meta_enrich_status"
LOCK_PATH = "/app/cache/plugin_meta_enrich.lock"
BOOK_KINDS = ("book", "novel", "unspecified")
BATCH = 40
PAUSE = 1.2            # 요청 사이 간격(초) - 카카오 초당 한도보다 한참 느리게
IDLE_SLEEP = 1800      # 할 일이 없거나 한도를 다 썼을 때 쉬는 시간
RETRY_DAYS = 30


def _norm(s):
    return re.sub(r"[^0-9a-z가-힣一-鿿]", "", str(s or "").lower())


def clean_title(s):
    t = re.sub(r"\.(epub|pdf|txt|zip|cbz|mobi)$", "", str(s or ""), flags=re.I)
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|〔[^〕]*〕", " ", t)
    t = re.split(r"[：:]|\s-\s|_", t)[0]
    t = re.sub(r"\s(고용량|저용량|완결|완|개정판|합본|특별판|리커버)\s*$", " ", t)
    t = re.sub(r"\s*(\d+\s*권|[상중하]|[ⅠⅡⅢⅣⅤ]|\d+)\s*$", " ", t)
    return re.sub(r"\s+", " ", t).strip(" ._-")


class MetaEnrichMetadataProvider(BaseMetadataProvider):
    id = "meta_enrich"
    name = "메타데이터 자동 보강 (카카오)"
    is_searchable = False
    config_schema = [
        {"key": "kakao_key", "label": "카카오 REST API 키", "type": "password"},
        {"key": "daily_limit", "label": "하루 최대 조회 수", "type": "number", "default": 20000},
        {"key": "fill_cover", "label": "표지가 없으면 카카오 표지 주소로 채우기 (작은 이미지)", "type": "checkbox", "default": False},
    ]
    dashboard_widget = {
        "title": "메타데이터 자동 보강", "subtitle": "카카오 책 검색으로 빈 칸 채우기",
        "icon": "fa-solid fa-wand-magic-sparkles", "limit": 6, "supported_types": ["general"],
    }

    def search(self, db_type, query):
        return []

    def apply(self, db_type, book_id, item_data):
        return False, "이 플러그인은 수동 적용을 지원하지 않습니다."

    # ------------------------------------------------------------ storage
    def _gw(self):
        return self.get_db_gateway("general")

    def _ensure_table(self):
        self._gw().execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
            book_id INTEGER PRIMARY KEY, status TEXT, detail TEXT, tried_at TEXT)""")

    def _cfg(self):
        try:
            return self.get_plugin_config("general", default={}) or {}
        except Exception:
            return {}

    def _budget_key(self):
        return "calls:" + datetime.now().strftime("%Y%m%d")

    def _calls_today(self):
        try:
            return int(self.cache_get(self._budget_key()) or 0)
        except Exception:
            return 0

    def _count_call(self):
        n = self._calls_today() + 1
        try:
            self.cache_set(self._budget_key(), str(n), ttl=2 * 86400)
        except Exception:
            pass
        return n

    # ------------------------------------------------------------ kakao
    def _kakao(self, key, query):
        q = urllib.parse.urlencode({"query": query, "target": "title", "size": 10})
        req = urllib.request.Request(f"https://dapi.kakao.com/v3/search/book?{q}",
                                     headers={"Authorization": f"KakaoAK {key}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8")).get("documents") or []

    @staticmethod
    def _pick(docs, title, author):
        want = _norm(title)
        a = _norm(re.split(r"[,&/·]| 외| 지음| 저", author or "")[0])
        hits = []
        for d in docs:
            if _norm(clean_title(d.get("title"))) != want and _norm(d.get("title")) != want:
                continue
            auth = _norm("".join(d.get("authors") or []))
            if a and auth and a not in auth and auth not in a:
                continue
            hits.append(d)
        if not hits:
            return None, "no_match"
        if not a and len({_norm("".join(h.get("authors") or [])) for h in hits}) > 1:
            return None, "ambiguous"   # 작가 정보 없이 서로 다른 작가의 같은 제목 → 건너뜀
        hits.sort(key=lambda d: d.get("datetime") or "9999")   # 가장 이른 판
        return hits[0], "ok"

    # ------------------------------------------------------------ work
    def _candidates(self, limit):
        retry_before = (datetime.now() - timedelta(days=RETRY_DAYS)).isoformat()
        kinds = ",".join(f"'{k}'" for k in BOOK_KINDS)
        return self._gw().fetch_all(f"""
            SELECT b.id, b.title, b.series_name, b.author, b.isbn, b.publisher, b.release_date,
                   b.summary, b.cover_image
            FROM books b JOIN libraries l ON l.id = b.library_id
            LEFT JOIN {TABLE} s ON s.book_id = b.id
            WHERE COALESCE(b.is_deleted, 0) = 0 AND COALESCE(b.metadata_locked, 0) = 0
              AND l.content_kind IN ({kinds})
              AND (COALESCE(b.isbn, '') = '' OR COALESCE(b.publisher, '') = ''
                   OR COALESCE(b.summary, '') = '' OR COALESCE(b.release_date, '') = '')
              AND (s.book_id IS NULL OR (s.status != 'ok' AND s.tried_at < ?))
            ORDER BY b.id DESC LIMIT ?""", (retry_before, limit)) or []

    def _mark(self, book_id, status, detail=""):
        self._gw().execute(f"INSERT OR REPLACE INTO {TABLE} (book_id, status, detail, tried_at) VALUES (?, ?, ?, ?)",
                           (book_id, status, detail[:300], datetime.now().isoformat()))

    def _apply_doc(self, row, doc, fill_cover):
        sets, args = [], []
        isbn = ""
        for tok in (doc.get("isbn") or "").split():
            if len(tok) == 13:
                isbn = tok
        if not isbn:
            isbn = (doc.get("isbn") or "").split(" ")[0]
        fields = {
            "isbn": isbn,
            "publisher": doc.get("publisher") or "",
            "release_date": (doc.get("datetime") or "")[:10],
            "summary": (doc.get("contents") or "").strip(),
        }
        if fill_cover:
            fields["cover_image"] = doc.get("thumbnail") or ""
        for col, val in fields.items():
            if val and not (row.get(col) or "").strip():
                sets.append(f"{col} = ?")
                args.append(val)
        if not row.get("author") and doc.get("authors"):
            sets.append("author = ?")
            args.append(", ".join(doc["authors"]))
        if not sets:
            return 0
        args.append(row["id"])
        # 다른 프로세스가 그 사이 값을 넣었으면 덮어쓰지 않도록 metadata_locked도 다시 확인
        self._gw().execute(f"UPDATE books SET {', '.join(sets)} WHERE id = ? AND COALESCE(metadata_locked, 0) = 0",
                           tuple(args))
        return len(sets)

    def run_batch(self):
        cfg = self._cfg()
        key = (cfg.get("kakao_key") or "").strip()
        if not key:
            return {"status": "no_key"}
        limit = int(cfg.get("daily_limit") or 20000)
        fill_cover = cfg.get("fill_cover", False) in (True, "true", "1", 1)
        self._ensure_table()
        done = filled = 0
        for row in self._candidates(BATCH):
            if self._calls_today() >= limit:
                return {"status": "limit", "done": done, "filled": filled}
            row = dict(row)
            title = clean_title(row.get("title")) or clean_title(row.get("series_name"))
            if len(_norm(title)) < 2:
                self._mark(row["id"], "skip", "title too short")
                continue
            try:
                docs = self._kakao(key, title)
                self._count_call()
            except Exception as e:
                msg = str(e)
                if "401" in msg or "403" in msg:
                    self.report_problem("bad_key", title="카카오 키가 거부되었습니다",
                                        detail="설정 → 플러그인 → 메타데이터 자동 보강에서 키를 확인하세요.",
                                        severity="action_required")
                    return {"status": "bad_key"}
                if "429" in msg:
                    return {"status": "limit", "done": done, "filled": filled}
                self._mark(row["id"], "error", msg)
                time.sleep(PAUSE)
                continue
            doc, why = self._pick(docs, title, row.get("author"))
            if doc:
                n = self._apply_doc(row, doc, fill_cover)
                self._mark(row["id"], "ok", f"{n} fields")
                filled += 1 if n else 0
            else:
                self._mark(row["id"], why)
            done += 1
            time.sleep(PAUSE)
        self.resolve_problem("bad_key")
        return {"status": "ok" if done else "idle", "done": done, "filled": filled}

    def _loop(self):
        lock = open(LOCK_PATH, "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # 워커가 바뀌어도 하나만 돈다
        except OSError:
            return
        time.sleep(60)
        while True:
            try:
                res = self.run_batch()
                st = res.get("status")
                try:
                    self.cache_set("last", json.dumps({**res, "at": datetime.now().strftime("%m-%d %H:%M")}), ttl=7 * 86400)
                except Exception:
                    pass
                time.sleep(IDLE_SLEEP if st in ("no_key", "limit", "idle", "bad_key") else 5)
            except Exception as e:
                print(f"[meta_enrich] batch error: {e}")
                time.sleep(600)

    def start_background_service(self, db_type):
        threading.Thread(target=self._loop, name="meta_enrich", daemon=True).start()

    # ------------------------------------------------------------ dashboard
    def get_dashboard_data(self, db_type, limit=6):
        try:
            self._ensure_table()
            rows = self._gw().fetch_all(f"SELECT status, COUNT(*) AS n FROM {TABLE} GROUP BY status") or []
            counts = {r["status"]: r["n"] for r in rows}
            last = json.loads(self.cache_get("last") or "{}")
        except Exception:
            counts, last = {}, {}
        label = {"ok": "채움", "no_match": "못 찾음", "ambiguous": "애매해서 건너뜀", "error": "오류", "skip": "제외"}
        items = [{"item_type": "metric", "metric": "오늘 조회", "value": f"{self._calls_today():,}건",
                  "description": f"마지막 실행 {last.get('at', '-')} ({last.get('status', '대기')})"}]
        for k, v in label.items():
            if counts.get(k):
                items.append({"item_type": "metric", "metric": v, "value": f"{counts[k]:,}권"})
        if not (self._cfg().get("kakao_key") or "").strip():
            items.insert(0, {"item_type": "metric", "metric": "카카오 키 필요", "value": "설정 필요",
                             "description": "설정 → 플러그인 → 메타데이터 자동 보강에 키를 입력하세요."})
        return {"success": True, "items": items[:limit]}
