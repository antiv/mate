"""What the release check looks at: every dashboard page signed in, and the clients' paths."""

import json
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional
from urllib.parse import urlparse

import httpx

PROMPT = "This is a release check. Reply with one short sentence."
END_USER = "release-check"


@dataclass
class Result:
    name: str
    ok: Optional[bool]  # None: skipped
    detail: str = ""


def landed_on_login(url: str) -> bool:
    return urlparse(url).path.rstrip("/") == "/login"


def check_pages(url: str, username: str, password: str, pages: Iterable[str], agent: str) -> List[Result]:
    """Signs in through the form, as a person does, then opens each page.

    A page fails when it lands on /login, logs a console or script error, or MATE answers
    one of its requests with 400 or more.
    """
    from playwright.sync_api import sync_playwright
    results: List[Result] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
            page.goto(url + "/login")
            page.fill("#username", username)
            page.fill("#password", password)
            page.click("button[type=submit]")
            try:
                page.wait_for_url("**/dashboard/**", timeout=30000)
            except Exception:
                return [Result("sign in through the form", False, f"stayed on {urlparse(page.url).path}")]
            results.append(Result("sign in through the form", True))
            problems: List[str] = []
            page.on("console", lambda m: m.type == "error" and problems.append(f"console: {m.text[:300]}"))
            page.on("pageerror", lambda e: problems.append(f"script error: {str(e)[:300]}"))
            page.on("response", lambda r: r.status >= 400 and r.url.startswith(url)
                    and problems.append(f"HTTP {r.status}: {r.url[len(url):][:200]}"))
            for path in pages:
                problems.clear()
                page.goto(url + path.replace("{agent_name}", agent).replace("{token}", "unknown"), wait_until="load")
                page.wait_for_timeout(1500)
                if landed_on_login(page.url):
                    problems.insert(0, "landed on /login")
                results.append(Result(path, not problems, "; ".join(dict.fromkeys(problems))))
        finally:
            browser.close()
    return results


def sse_events(body: str) -> List[dict]:
    events = []
    for line in body.splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            try:
                events.append(json.loads(line[len("data: "):]))
            except ValueError:
                pass
    return events


def reply_text(events: List[dict]) -> str:
    """The text of an ADK event stream's final, non-partial events."""
    return "".join(part.get("text") or "" for e in events if not e.get("partial")
                   for part in (e.get("content") or {}).get("parts") or [])


def run_error(events: List[dict]) -> str:
    return next((str(e.get("error") or e.get("errorMessage")) for e in events
                 if e.get("error") or e.get("errorMessage")), "")


class Clients:
    """The three ways MATE's clients call it: the OpenAI API with a personal access token,
    /run_sse through the proxy with the admin's credentials, and the widget."""

    def __init__(self, url: str, username: str, password: str, project_of: Callable[[str], int]) -> None:
        self.url = url
        self.basic = httpx.BasicAuth(username, password)
        self.project_of = project_of
        self.http = httpx.Client(base_url=url, timeout=180, headers={"Origin": url})

    def check(self, agents: List[str], spend: bool, widget_agent: str = "", own_agent: str = "") -> List[Result]:
        results: List[Result] = []
        token = self.http.post("/dashboard/api/tokens", auth=self.basic, json={"name": "release check"})
        if token.status_code != 200:
            return [Result("create a personal access token", False, f"HTTP {token.status_code}: {token.text[:300]}")]
        pat = {"Authorization": f"Bearer {token.json()['token']}"}

        models = self.http.get("/v1/models", headers=pat)
        listed = [m["id"] for m in models.json().get("data", []) if m["id"] != own_agent] if models.status_code == 200 else []
        results.append(Result("OpenAI API: /v1/models with a token", models.status_code == 200,
                              f"{len(listed)} agents" if models.status_code == 200 else f"HTTP {models.status_code}"))
        agents = agents or listed
        missing = [a for a in agents if a not in listed]
        if missing:
            results.append(Result("OpenAI API: the agents are listed", False, "not listed: " + ", ".join(missing)))
        if not agents:
            results.append(Result("client paths", None, "no agent is exposed as a model; name one with --agent"))
            return results

        bearer = self.http.post("/auth/token", auth=self.basic)
        bearer_ok = bearer.status_code == 200
        results.append(Result("/auth/token", bearer_ok, "" if bearer_ok else f"HTTP {bearer.status_code}"))
        # How a client's server calls the proxy: as the admin, with Basic auth or /auth/token's bearer
        admins = [("basic auth", {})]
        if bearer_ok:
            admins.append(("bearer token", {"Authorization": f"Bearer {bearer.json()['access_token']}"}))

        apps = self.http.get("/list-apps", auth=self.basic)
        absent = [a for a in agents if a not in (apps.json() if apps.status_code == 200 else [])]
        results.append(Result("proxy: /list-apps", apps.status_code == 200 and not absent,
                              f"HTTP {apps.status_code}" if apps.status_code != 200 else ("missing: " + ", ".join(absent) if absent else "")))

        if not spend:
            results += [self._session(agents[0], how, headers) for how, headers in admins]
            results.append(Result("completions, /run_sse and the widget", None, "no model key given (--model-key)"))
            return results

        for agent in agents:
            results.append(self._completion(agent, pat))
        results.append(self._streamed_completion(agents[0], pat))
        results += [self._run_sse(agents[0], how, headers) for how, headers in admins]
        results.append(self._widget(widget_agent) if widget_agent
                       else Result("widget", None, "no agent has a widget key"))
        return results

    def _auth(self, headers: dict) -> dict:
        return {"headers": headers} if headers else {"auth": self.basic}

    def _completion(self, agent: str, pat: dict) -> Result:
        name = f"OpenAI API: completion of {agent}"
        resp = self.http.post("/v1/chat/completions", headers=pat, json={
            "model": agent, "user": END_USER, "messages": [{"role": "user", "content": PROMPT}]})
        if resp.status_code != 200:
            return Result(name, False, f"HTTP {resp.status_code}: {resp.text[:300]}")
        text = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return Result(name, bool(text.strip()), text[:80] if text.strip() else "empty reply")

    def _streamed_completion(self, agent: str, pat: dict) -> Result:
        name = f"OpenAI API: streamed completion of {agent}"
        with self.http.stream("POST", "/v1/chat/completions", headers=pat, json={
                "model": agent, "stream": True, "user": END_USER,
                "messages": [{"role": "user", "content": PROMPT}]}) as resp:
            body = resp.read().decode("utf-8", "replace")
        if resp.status_code != 200:
            return Result(name, False, f"HTTP {resp.status_code}: {body[:300]}")
        done = body.rstrip().endswith("data: [DONE]")
        text = "".join(((c.get("choices") or [{}])[0].get("delta") or {}).get("content") or "" for c in sse_events(body))
        return Result(name, done and bool(text.strip()), text[:80] if done and text.strip() else "no text or no [DONE]")

    def _session(self, agent: str, how: str, headers: dict) -> Result:
        resp = self.http.post(f"/apps/{agent}/users/{END_USER}/sessions", json={}, **self._auth(headers))
        ok = resp.status_code == 200 and bool(resp.json().get("id"))
        return Result(f"proxy: a session of {agent}, {how}", ok, "" if ok else f"HTTP {resp.status_code}: {resp.text[:300]}")

    def _run_sse(self, agent: str, how: str, headers: dict) -> Result:
        name = f"proxy: /run_sse of {agent}, {how}"
        session = self.http.post(f"/apps/{agent}/users/{END_USER}/sessions", json={}, **self._auth(headers))
        if session.status_code != 200:
            return Result(name, False, f"session: HTTP {session.status_code}: {session.text[:300]}")
        resp = self.http.post("/run_sse", json={
            "app_name": agent, "user_id": END_USER, "session_id": session.json()["id"], "streaming": True,
            "new_message": {"role": "user", "parts": [{"text": PROMPT}]}}, **self._auth(headers))
        if resp.status_code != 200:
            return Result(name, False, f"HTTP {resp.status_code}: {resp.text[:300]}")
        events = sse_events(resp.text)
        text, error = reply_text(events), run_error(events)
        return Result(name, bool(text.strip()) and not error, error[:300] or text[:80] or "empty reply")

    def _widget(self, agent: str) -> Result:
        name = f"widget: chat with {agent}"
        key = self.http.post("/dashboard/api/widget-keys", auth=self.basic, json={
            "project_id": self.project_of(agent), "agent_name": agent, "label": "release check"})
        if key.status_code != 200:
            return Result(name, False, f"widget key: HTTP {key.status_code}: {key.text[:300]}")
        resp = self.http.post("/widget/api/chat", json={"message": PROMPT, "user_id": END_USER},
                              headers={"X-Widget-Key": key.json()["key"]["api_key"]})
        if resp.status_code != 200:
            return Result(name, False, f"HTTP {resp.status_code}: {resp.text[:300]}")
        events = sse_events(resp.text)
        if not events or not events[0].get("session_id"):
            return Result(name, False, "no session in the first event")
        text, error = reply_text(events[1:]), run_error(events[1:])
        return Result(name, bool(text.strip()) and not error, error[:300] or text[:80] or "empty reply")
