#!/usr/bin/env python3
"""Pulse watchdog: checks from outside that the home server (Jetson), the crawl and the published data are alive,
and tells the owner through one GitHub issue in this repo (label `watchdog`): opened when something is wrong,
commented when the findings change, closed when all is well again. GitHub notifies the owner (mail, GitHub app).
App users never see it. Stdlib only; runs in the data repo's Actions (.github/workflows/watchdog.yml).

Env: GITHUB_TOKEN, GITHUB_REPOSITORY (owner/name), WATCHDOG_MENTION (login to notify, optional), DRY_RUN=1 to print.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

LABEL = "watchdog"
FEED_MAX_AGE = timedelta(hours=8)        # the Jetson pushes every 6 h
DATA_MAX_AGE = timedelta(hours=14)       # a crawl publishes several times a day
HOME_FILE_MAX_AGE = timedelta(hours=30)  # Passo's feed file (the CI refuses it after 72 h)
MIN_CITIES, MIN_EVENTS = 250, 100_000


def _age(iso: str | None, now: datetime) -> timedelta | None:
    if not iso:
        return None
    return now - datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _h(td: timedelta) -> str:
    return f"{td.total_seconds() / 3600:.0f} saat"


def findings(state: dict, now: datetime) -> list[str]:
    """Problems, one line each (Turkish: the owner reads them). Empty = all well. `state` keys: feedTime,
    feedMessage, manifest {generatedAt, cities, events}, homeFileTime, lastCrawl {conclusion, url, createdAt}."""
    out = []
    age = _age(state.get("feedTime"), now)
    if age is None or age > FEED_MAX_AGE:
        out.append((f"Jetson sinyali yok: llm-feed dalına son gönderim {_h(age)} önce" if age else
                    "Jetson sinyali okunamadı (llm-feed dalı)")
                   + " (normalde 6 saatte bir). Jetson kapalı, ağsız ya da zamanlayıcısı durmuş olabilir.")
    msg = state.get("feedMessage") or ""
    if m := re.search(r"home: (\d+)/(\d+) home sources written", msg):
        if int(m[1]) < int(m[2]):
            out.append(f"Jetson'daki ev kaynakları (Passo, Siteler) eksik yazıldı: {m[1]}/{m[2]}.")
    elif "home:" in msg or "FAILED" in msg:
        out.append(f"Jetson'ın son çalışmasında hata: {msg[:200]}")
    if "LLM server down" in msg:
        out.append("Jetson'daki LLM sunucusu cevap vermedi.")
    home = _age(state.get("homeFileTime"), now)
    if home is None or home > HOME_FILE_MAX_AGE:
        out.append((f"Passo verisi eski: İstanbul dosyası {_h(home)} önce yazıldı" if home else
                    "Passo verisi okunamadı (llm-feed dalında v1/istanbul/passo.json yok)")
                   + " — 72 saati geçince Passo etkinlikleri yenilenmez.")
    man = state.get("manifest") or {}
    data = _age(man.get("generatedAt"), now)
    if data is None or data > DATA_MAX_AGE:
        out.append((f"Uygulamadaki veri {_h(data)} önce yenilendi" if data else "Yayındaki veri (manifest) okunamadı")
                   + "; crawl çalışmıyor olabilir.")
    if man and (man.get("cities", 0) < MIN_CITIES or man.get("events", 0) < MIN_EVENTS):
        out.append(f"Yayındaki veri beklenenden az: {man.get('cities')} şehir, {man.get('events')} etkinlik "
                   f"(en az {MIN_CITIES} şehir / {MIN_EVENTS} etkinlik beklenir).")
    crawl = state.get("lastCrawl") or {}
    if crawl.get("conclusion") not in (None, "success", "skipped", "cancelled"):
        out.append(f"Son crawl başarısız ({crawl.get('conclusion')}, {crawl.get('createdAt')}): {crawl.get('url')}")
    return out


class GitHub:
    def __init__(self, repo: str, token: str):
        self.repo, self.token = repo, token

    def call(self, path: str, method: str = "GET", body: dict | None = None, raw: bool = False):
        url = path if path.startswith("http") else f"https://api.github.com/repos/{self.repo}{path}"
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Accept", "application/vnd.github.raw" if raw else "application/vnd.github+json")
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read().decode()
        return text if raw else (json.loads(text) if text else None)


def gather(gh: GitHub) -> dict:
    state: dict = {}
    try:
        c = gh.call("/commits/llm-feed")
        state["feedTime"], state["feedMessage"] = c["commit"]["committer"]["date"], c["commit"]["message"]
    except (urllib.error.URLError, KeyError) as e:
        print("feed:", e)
    try:
        state["homeFileTime"] = json.loads(gh.call("/contents/v1/istanbul/passo.json?ref=llm-feed", raw=True))["generatedAt"]
    except (urllib.error.URLError, KeyError, ValueError) as e:
        print("home file:", e)
    try:
        m = json.loads(gh.call("/contents/v1/manifest.json?ref=gh-pages", raw=True))
        # crawledAt: the last FULL crawl (a quick Sites publish moves generatedAt only); older data has none.
        state["manifest"] = {"generatedAt": m.get("crawledAt") or m.get("generatedAt"), "cities": len(m.get("cities", [])),
                             "events": sum(c.get("eventCount", 0) for c in m.get("cities", []))}
    except (urllib.error.URLError, KeyError, ValueError) as e:
        print("manifest:", e)
    try:
        runs = gh.call("/actions/workflows/crawl.yml/runs?status=completed&per_page=10")["workflow_runs"]
        # A run the guard skipped finishes "success" within a minute; the last real outcome is what counts.
        def minutes(r):
            return (_age(r["run_started_at"], datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")))
                    or timedelta()).total_seconds() / 60
        real = [r for r in runs if r["conclusion"] != "success" or minutes(r) > 5]
        if real:
            r = real[0]
            state["lastCrawl"] = {"conclusion": r["conclusion"], "url": r["html_url"], "createdAt": r["created_at"]}
    except (urllib.error.URLError, KeyError) as e:
        print("runs:", e)
    return state


def report(gh: GitHub, problems: list[str], now: datetime, mention: str | None) -> str:
    issues = gh.call(f"/issues?state=open&labels={LABEL}&per_page=5") or []
    open_issue = issues[0] if issues else None
    stamp = now.strftime("%Y-%m-%d %H:%M UTC")
    text = "\n".join(f"- {p}" for p in problems)
    if not problems:
        if open_issue:
            gh.call(f"/issues/{open_issue['number']}/comments", "POST", {"body": f"{stamp}: hepsi düzeldi, kapatıyorum."})
            gh.call(f"/issues/{open_issue['number']}", "PATCH", {"state": "closed"})
            return "closed"
        return "all well"
    if open_issue:
        if text in (open_issue.get("body") or ""):
            return "unchanged"
        comments = gh.call(f"/issues/{open_issue['number']}/comments?per_page=100") or []
        if comments and text in (comments[-1].get("body") or ""):
            return "unchanged"
        gh.call(f"/issues/{open_issue['number']}/comments", "POST", {"body": f"{stamp}\n\n{text}"})
        return "commented"
    who = f"@{mention} " if mention else ""
    gh.call("/issues", "POST", {"title": f"Pulse watchdog: {len(problems)} sorun", "labels": [LABEL],
                                "body": f"{who}{stamp} kontrolünde:\n\n{text}\n\nDüzelince bu kayıt kendiliğinden kapanır."})
    return "opened"


def main() -> int:
    now = datetime.now(timezone.utc)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    state = gather(gh)
    problems = findings(state, now)
    print(json.dumps(state, ensure_ascii=False, indent=1))
    print("\n".join(problems) or "all well")
    if os.environ.get("DRY_RUN"):
        return 0
    print("issue:", report(gh, problems, now, os.environ.get("WATCHDOG_MENTION") or None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
