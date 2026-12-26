#!/usr/bin/env python3
"""warden_packet.py - Warden kit evidence-packet generator. Probes one zero-output
company's named board family + the other canned families (greenhouse/lever/ashby/workday/workable/
smartrecruiters/phenom/gem; status-code method: 200 live, 404 dead, 422 wrong workday datacenter; GET 404/429
retried once per F218 single-404 fallacy). Emits counts + a verdict-class RECOMMENDATION - the kit
never issues verdicts, the lead judges. Blocked probes (network error / 403 / 5xx / parse) map to
UNPROBED-RETRY, never GONE/MOVED (403 is a known fake-death class here). Unsupported families map
to UNPROBED-FAMILY + custom-door pointer. Usage: packet <board-id> [--artifact PATH] | --self-test."""
import argparse, json, os, re, sys, threading, time, urllib.request, urllib.error, urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARTIFACT_KEY = "data/warden_triage_queue.json"  # the CI build's output on R2; --artifact reads a local file instead
SECRETS = Path(os.environ.get("WARDEN_SECRETS", str(Path.home() / ".secrets/r2-zjp.env")))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
BASES = {"greenhouse": "https://boards-api.greenhouse.io", "lever": "https://api.lever.co",
         "ashby": "https://api.ashbyhq.com", "smartrecruiters": "https://api.smartrecruiters.com",
         "workable": "https://www.workable.com", "workday": "https://{host}",
         "phenom": "https://{host}", "gem": "https://api.gem.com"}
US_RE = re.compile(r"\bUnited States\b|\bU\.S\.A?\b|\bUSA\b|,?\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b(?![-A-Za-z])")
INTERN_RE = re.compile(r"\bintern", re.I)
LEVER_CC = {"US": "United States", "CA": "Canada", "GB": "United Kingdom", "DE": "Germany", "FR": "France", "IN": "India", "SG": "Singapore", "AU": "Australia"}
ROUTING = {"LIVE-UNFETCHED": "AGG (fetcher work - our gap)", "MOVED": "Intake (new board mapping)",
           "EMPTY": "Registry (lead judges died vs seasonal)", "GONE": "Registry (lead judges)",
           "STALE-DATED-CANDIDATE": "lead dated-probe vs the 14d anchor; pass negative -> stale-dated stands (reopen: fresh dated postings)",
           "MOVED-CANDIDATE": "lead judges - repoint via supply-change-preflight (variant-slug hit)",
           "UNPROBED-RETRY": "re-run the sweep; blocked probes are a fake-death class - never file died from one",
           "UNPROBED-FAMILY": "custom-door method: docs/module-guides/SUP.md, section 6, 'Find the real door'; a session probes the door"}
ZERO_POOL_FLAG = "company_missing_from_final_output"  # relocation gate scope: zero-output rows only
DEAD, BLOCKED = (404, 410), (0, 403, 500, 502, 503, 504)


def _summarize(rows, url):
    """[(title, location)] -> board/US/intern counts + evidence quote."""
    return {"status": 200, "total": len(rows), "us": sum(1 for r in rows if US_RE.search(r[1] or "")),
            "intern": sum(1 for r in rows if INTERN_RE.search(r[0] or "")),
            "quote": f'"{rows[0][0]}" ({rows[0][1]})' if rows else "(empty listing)", "url": url}


def _dead(url, code, extra=None):
    return {**{"status": code, "error": f"HTTP {code}", "url": url}, **(extra or {})}


def _get(url, attempts=2):
    for i in range(attempts):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                return r.status, json.loads(r.read(4_000_000))
        except urllib.error.HTTPError as e:
            if e.code in (404, 429) and i < attempts - 1:
                time.sleep(0.6)
                continue
            return e.code, None
        except Exception as e:
            if i < attempts - 1:  # a connection-level error gets the same single retry as 404/429
                time.sleep(0.6)
                continue
            return 0, str(e)


def _post(url, body):
    try:
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={**UA, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, json.loads(r.read(2_000_000))
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


def _rows_gh(d):
    return [(j.get("title", ""), (j.get("location") or {}).get("name", "")) for j in d.get("jobs", [])]


def _rows_lv(d):
    cc = lambda j: LEVER_CC.get(str(j.get("country") or "").upper(), str(j.get("country") or ""))
    return [(j.get("text", ""), (cc(j) + " " + " ".join(j.get("tags", {}).get("location", []))).strip())
            for j in (d if isinstance(d, list) else [])]


def _rows_as(d):
    out = []
    for j in d.get("jobs", []):
        a = (j.get("address") or {}).get("postalAddress") or {}
        out.append((j.get("title", ""), " ".join(str(x) for x in [j.get("location", "")] +
                   [a.get(k) for k in ("addressLocality", "addressRegion", "addressCountry") if a.get(k)])))
    return out


def _rows_sr(d):
    loc = lambda j: ", ".join(str((j.get("location") or {}).get(k)) for k in ("city", "region", "country")
                              if (j.get("location") or {}).get(k))
    return [(j.get("name", ""), loc(j)) for j in d.get("content", [])]


def _rows_wk(d):
    return [(j.get("title", ""), ", ".join(str(x) for x in ((j.get("location") or {}).get("city"),
            (j.get("location") or {}).get("country")) if x)) for j in d.get("jobs", [])]


def _page_note(r, rows):
    if r["total"] > len(rows):
        r["count_basis"] = f"us/intern counted on first {len(rows)} postings of {r['total']}"
    return r


def _get_probe(path_fn, rows_fn, total_fn=None):
    """GET family probe: 200 -> summarize rows; otherwise dead/blocked with the status code."""
    def probe(slug):
        url = path_fn(slug)
        code, d = _get(url)
        if code != 200:
            return _dead(url, code)
        rows = rows_fn(d)
        r = _summarize(rows, url)
        if total_fn:
            r["total"] = total_fn(d, r)
        return _page_note(r, rows)
    return probe


def _parse_wd_entry(slug):
    """Parse Workday entry shapes: 'tenant.wdN:Site', 'tenant.wdN.myworkdayjobs.com:Site', or URL."""
    s = (slug or "").strip()
    if not s:
        return None, None, None
    m_url = re.match(r"https?://([a-z0-9.-]+)(/.*)?$", s, re.I)
    if m_url:
        host = m_url.group(1).lower()
        path = (m_url.group(2) or "").strip("/")
        segs = [p for p in path.split("/") if p]
        site = None
        if segs:
            if re.match(r"^[a-z]{2}(-[a-z]{2})?$", segs[0], re.I) and len(segs) >= 2:
                site = segs[1]
            elif segs[0].lower() not in ("wday", "cxs"):
                site = segs[0]
        return host, host.split(".")[0], site
    m_colon = re.match(r"^([a-z0-9-]+\.wd\d+(?:\.myworkdayjobs\.com)?):([A-Za-z0-9_.-]+)$", s, re.I)
    if m_colon:
        host = m_colon.group(1).lower()
        if not host.endswith(".myworkdayjobs.com"):
            host += ".myworkdayjobs.com"
        return host, host.split(".")[0], m_colon.group(2)
    return None, None, None


def p_workday(slug):
    """CXS status-code method. Accepts tenant.wdN:Site or URL; wrong site 404, wrong datacenter 422."""
    host, tenant, explicit_site = _parse_wd_entry(slug)
    if not host:
        return {"status": None, "error": "not a workday tenant/site or URL - family not applicable for this slug"}
    if not explicit_site:
        return {"status": None, "error": "workday slug carries no site segment (bare tenant URL) - use custom-door method"}
    base = BASES["workday"].format(host=host)
    sites = [explicit_site]
    code, tried, url = None, [], ""
    for site in sites:
        url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
        code, d = _post(url, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
        tried.append(f"{site}:{code}")
        if code == 200 and isinstance(d, dict):
            rows = [(p.get("title", ""), p.get("locationsText", "")) for p in d.get("jobPostings", [])]
            r = _summarize(rows, url)
            r["total"] = d.get("total", r["total"])
            return {**_page_note(r, rows), "sites_tried": tried}
        if code == 422:
            break  # tenant/datacenter dead - site variants cannot fix it
    return _dead(url, code, {"sites_tried": tried})


def p_phenom(slug):
    """Phenom /widgets POST probe. Accepts full careers URL or bare host (e.g. careers.company.com)."""
    s = (slug or "").strip()
    m_url = re.match(r"https?://([a-z0-9.-]+)", s, re.I)
    if m_url:
        host = m_url.group(1).lower()
    elif re.match(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$", s, re.I) and ".myworkdayjobs.com" not in s.lower():
        host = s.lower()
    else:
        return {"status": None, "error": "not a phenom host/URL - family not applicable for this slug"}
    url = f"{BASES['phenom'].format(host=host)}/widgets"
    body = {"lang": "en_us", "deviceType": "desktop", "country": "us", "pageName": "search-results",
            "ddoKey": "refineSearch", "sortBy": "", "subsearch": "", "from": 0, "jobs": True,
            "counts": True, "size": 20, "clearAll": False, "jdsource": "facets",
            "isSliderEnable": False, "siteType": "external", "keywords": "", "global": True,
            "selected_fields": {}}
    code, d = _post(url, body)
    if code != 200 or not isinstance(d, dict):
        return _dead(url, code)
    rs = d.get("refineSearch") or {}
    jobs = (rs.get("data") or {}).get("jobs") or []
    rows = [(j.get("title", ""), j.get("cityStateCountry") or j.get("location") or "") for j in jobs]
    r = _summarize(rows, url)
    r["total"] = rs.get("totalHits", r["total"])
    return _page_note(r, rows)


PROBES = {"greenhouse": _get_probe(lambda s: f"{BASES['greenhouse']}/v1/boards/{s}/jobs", _rows_gh),
          "lever": _get_probe(lambda s: f"{BASES['lever']}/v0/postings/{s}?mode=json", _rows_lv),
          "ashby": _get_probe(lambda s: f"{BASES['ashby']}/posting-api/job-board/{s}", _rows_as),
          "smartrecruiters": _get_probe(lambda s: f"{BASES['smartrecruiters']}/v1/companies/{s}/postings?limit=100",
                                        _rows_sr, lambda d, r: d.get("totalFound", r["total"])),
          "workable": _get_probe(lambda s: f"{BASES['workable']}/api/accounts/{s.lower()}?details=true", _rows_wk),
          "gem": _get_probe(lambda s: f"{BASES['gem']}/job_board/v0/{s}/job_posts/",
                            lambda d: [(j.get("title", ""), (j.get("location") or {}).get("name", ""))
                                       for j in (d if isinstance(d, list) else [])],
                            lambda d, r: len(d) if isinstance(d, list) else r["total"]),
          "workday": p_workday,
          "phenom": p_phenom}


def packet(entry, now=None):
    now = now or datetime.now(timezone.utc)
    ats, slug = entry["ats"], entry["slug"]
    named = (PROBES[ats](slug) if ats in PROBES else
             {"status": None, "note": f"no canned probe for ats={ats}; custom-door method is a session step"})
    discovery, blocked, gate_probes = [], False, 0
    zero_pool = ZERO_POOL_FLAG in (entry.get("flags") or [])
    st = named.get("status")

    def relocation_pass():
        # F321 relocation gate (R2-R3): a zero-output row finalizes only after a recorded
        # pass - same-family dehyphenated variants included (full renames like Beacon's
        # beaconsoftware->beaconholdings stay custom-door; the Allen Control lesson is the
        # slug-variant class), cross-family slug + dehyphenated variants, stop on first live
        # hit, budget <=10 probes. Verdicts carry no automated 30d trip: the LEAD re-probes
        # any relocation verdict older than 30d before reusing it (WALLED-GATED precedent).
        nonlocal discovery, blocked, gate_probes
        for fam in PROBES:
            for v in dict.fromkeys([slug, slug.replace("-", "")]):
                if fam == ats and v == slug:
                    continue  # the named board itself is already probed above
                if gate_probes >= 10:
                    return
                gate_probes += 1
                r = PROBES[fam](v)
                if r.get("total"):
                    discovery.append({"family": fam, "slug": v, **r})
                    return
                if r.get("status") in BLOCKED:
                    blocked = True
            if discovery:
                return

    if named.get("total") and not zero_pool:
        recommendation = "LIVE-UNFETCHED"
    elif zero_pool and st is not None and st not in BLOCKED:
        relocation_pass()
        if discovery:
            same_slug = any(d["family"] != ats and d["slug"] == slug for d in discovery)
            recommendation = "MOVED" if same_slug else "MOVED-CANDIDATE"
        elif blocked:
            recommendation = "UNPROBED-RETRY"
        elif st == 200:
            recommendation = "STALE-DATED-CANDIDATE" if named.get("total") else "EMPTY"
        elif st in DEAD:
            recommendation = "GONE"
        else:
            recommendation = "UNPROBED-FAMILY"
    elif st in BLOCKED:
        recommendation = "UNPROBED-RETRY"  # 403/network/5xx: fake-death class - never GONE/MOVED off these
    else:  # named dead/unsupported on a non-zero-pool row: cross-family same-slug discovery
        for fam in PROBES:
            if fam == ats:
                continue
            for v in dict.fromkeys([slug, slug.replace("-", "")]):
                r = PROBES[fam](v)
                if r.get("total"):
                    discovery.append({"family": fam, "slug": v, **r})
                    break
                if r.get("status") in BLOCKED:
                    blocked = True
            if discovery:
                break
        if discovery:
            recommendation = "MOVED"
        elif blocked:
            recommendation = "UNPROBED-RETRY"
        elif st in DEAD:
            recommendation = "GONE"
        elif st == 200:
            recommendation = "EMPTY"
        else:
            recommendation = "UNPROBED-FAMILY"
    ff = entry.get("first_flagged")
    return {"company": entry["company"], "board": entry["key"], "ats": ats, "slug": slug,
            "finding": {"flags": entry.get("flags", []), "review_bucket": entry.get("review_bucket"),
                        "last_good_baseline": entry.get("baseline") or {"tech_us_count": entry.get("baseline_tech_us")},
                        "current": entry.get("current") or {"final_pool_total": entry.get("current_final")},
                        "first_flagged": ff,
                        "age_days": (now - datetime.fromisoformat(ff.replace("Z", "+00:00"))).days if ff else None},
            "named_board_probe": named, "discovery": discovery, "verdict_recommendation": recommendation,
            "relocation_check": ({"zero_pool": True, "ran": True, "probes": gate_probes,
                                  "variant_hits": len(discovery), "blocked_probe": blocked,
                                  "truncated": gate_probes >= 10}
                                 if zero_pool else None),
            "routing_hint": ROUTING.get(recommendation), "law": "recommendation only - the lead issues the verdict (kits never judge)",
            "evidence_quote": discovery[0]["quote"] if discovery else named.get("quote"),
            "issued_at": now.isoformat(timespec="seconds")}


def _serve(fixtures, port):
    """Minimal JSON fixture server for the self-test (localhost only); fixtures: path->(code,obj)."""
    class H(BaseHTTPRequestHandler):
        log_message = lambda self, *a: None
        def _hit(self):
            code, obj = fixtures.get(self.path.split("?")[0], (404, {}))
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b)
        do_GET = do_POST = _hit
    srv = HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def self_test():
    """Planted live/dead/moved/blocked fixtures on 127.0.0.1, fake slugs - zero real-company network."""
    fixtures = {"/v1/boards/selftest-live-co/jobs": (200, {"jobs": [
                    {"title": "Senior Software Engineer", "location": {"name": "Austin, TX"}},
                    {"title": "Data Engineer Intern", "location": {"name": "Austin, TX, United States"}},
                    {"title": "RF Engineer", "location": {"name": "Toronto, Canada"}}]}),
                "/posting-api/job-board/selftest-moved-co": (404, {}),
                "/v0/postings/selftest-moved-co": (200, [
                    {"text": "Hardware Intern", "country": "US", "tags": {"location": ["San Jose"]}},
                    {"text": "QA Engineer", "country": "US", "tags": {"location": []}}]),
                "/v1/boards/selftest-blocked-co/jobs": (403, {}),
                "/v0/postings/selftestmvco": (200, [
                    {"text": "Platform Engineer Intern", "country": "US", "tags": {"location": ["Denver"]}}]),
                "/wday/cxs/selftestwd/ExternalSite/jobs": (200, {"total": 2, "jobPostings": [
                    {"title": "Software Engineer Intern", "locationsText": "Austin, TX"},
                    {"title": "Accountant", "locationsText": "Toronto, Canada"}]}),
                "/widgets": (200, {"refineSearch": {"totalHits": 2, "data": {"jobs": [
                    {"title": "Junior Software Engineer", "cityStateCountry": "Seattle, WA, United States"},
                    {"title": "Hardware Intern", "cityStateCountry": "San Jose, CA, United States"}]}}})}
    srv = _serve(fixtures, 28471)
    saved = dict(BASES)
    BASES.update((k, "http://127.0.0.1:28471") for k in BASES)
    assert all(v.startswith("http://127.0.0.1") for v in BASES.values()), "self-test must stay on localhost"
    leaks, real_urlopen = [], urllib.request.urlopen

    def local_only(url, *a, **k):  # every probe calls urlopen: a base hardcoded outside BASES is caught here, by host
        host = urllib.parse.urlparse(getattr(url, "full_url", url)).hostname
        if host != "127.0.0.1":
            leaks.append(host)
            raise AssertionError(f"self-test probe left localhost: {host}")
        return real_urlopen(url, *a, **k)

    urllib.request.urlopen = local_only
    now = datetime(2026, 10, 28, tzinfo=timezone.utc)
    ent = lambda key, ats, slug: {"company": key.title(), "key": key, "ats": ats, "slug": slug,
                                  "flags": ["company_missing_from_final_output"],
                                  "first_flagged": "2026-09-04T00:00:00Z", "baseline_tech_us": 210}
    cases = [("selftest-live", "greenhouse", "selftest-live-co", "STALE-DATED-CANDIDATE", (3, 2, 1, 54), None),
             ("selftest-dead", "greenhouse", "selftest-dead-co", "GONE", None, None),
             ("selftest-moved", "ashby", "selftest-moved-co", "MOVED", None, "lever"),
             ("selftest-mv", "greenhouse", "selftest-mv-co", "MOVED-CANDIDATE", None, "lever"),
             ("selftest-blocked", "greenhouse", "selftest-blocked-co", "UNPROBED-RETRY", None, None),
             ("selftest-wd", "workday", "selftestwd.wd5:ExternalSite", "STALE-DATED-CANDIDATE", (2, 1, 1, 54), None),
             ("selftest-phenom", "phenom", "careers.selftest-phenom.test", "STALE-DATED-CANDIDATE", (2, 2, 1, 54), None)]
    failures = []
    try:
        for key, ats, slug, verdict, nb_expect, d_fam in cases:
            p = packet(ent(key, ats, slug), now)
            nb, ok = p["named_board_probe"], p["verdict_recommendation"] == verdict
            ok = ok and p.get("board") == key and "key" not in p  # the board id is never stored as `key`
            if nb_expect:  # (total, us, intern, age_days)
                ok = ok and (nb["total"], nb["us"], nb["intern"], p["finding"]["age_days"]) == nb_expect
                ok = ok and p["finding"]["last_good_baseline"] == {"tech_us_count": 210}
            if d_fam:  # moved: named board 404, discovery found the new family
                d0 = p["discovery"][0] if p["discovery"] else {}
                ok = ok and nb["status"] == 404 and d0.get("family") == d_fam and d0.get("intern") == 1 and p["evidence_quote"]
            if verdict in ("GONE", "UNPROBED-RETRY"):
                ok = ok and not p["discovery"]  # blocked probe never spawns discovery or a GONE
            if key == "selftest-live":  # F321 relocation gate: the pass must be recorded on zero-pool rows
                rc = p["relocation_check"]
                ok = ok and rc and rc["ran"] and rc["zero_pool"] and rc["variant_hits"] == 0
            if not ok:
                failures.append(f"{key}: {p}")
    finally:
        BASES.clear(); BASES.update(saved)
        urllib.request.urlopen = real_urlopen
        srv.shutdown()
    if leaks:
        failures.append(f"probes left localhost for {sorted(set(leaks))}; a family base is hardcoded outside BASES")
    if failures:
        for f in failures:
            print("FAIL:", f)
        return 1
    print("warden_packet self-test: PASS (live+zero-pool=STALE-DATED-CANDIDATE via relocation gate; dead=GONE; "
          "moved=MOVED via lever same-slug; moved-variant=MOVED-CANDIDATE; blocked-403=UNPROBED-RETRY no discovery; "
          "localhost-only, fake slugs, zero real-company network)")
    return 0


def _read_artifact(path):
    """Artifact source for `packet <board-id>`: --artifact PATH reads that local file; with no
    path the artifact is read from R2 (the CI build's output; credentials via WARDEN_SECRETS,
    default ~/.secrets/r2-zjp.env)."""
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    import boto3
    env = dict((m.group(1), m.group(2).strip('"\'')) for m in
               (re.match(r"export (\w+)=(.*)", l.strip()) for l in SECRETS.read_text().splitlines()) if m)
    missing = {"R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT", "R2_BUCKET_NAME"} - set(env)
    if missing:
        sys.exit(f"ERROR: {SECRETS} missing {sorted(missing)} - or pass --artifact PATH for a local file")
    s3 = boto3.client("s3", region_name="auto", endpoint_url=env["R2_ENDPOINT"],
                      aws_access_key_id=env["R2_ACCESS_KEY_ID"],
                      aws_secret_access_key=env["R2_SECRET_ACCESS_KEY"])
    return json.loads(s3.get_object(Bucket=env["R2_BUCKET_NAME"], Key=ARTIFACT_KEY)["Body"].read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", choices=["packet"])
    ap.add_argument("key", nargs="?")
    ap.add_argument("--artifact", default=None, help="local queue artifact path; default reads R2 " + ARTIFACT_KEY)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.cmd != "packet" or not a.key:
        ap.print_usage()
        return 1
    src = a.artifact or f"R2 {ARTIFACT_KEY}"
    rows = [{**r, "key": r.get("key", r.get("board"))}
            for r in _read_artifact(a.artifact)["rows"]]  # `board` in the artifact since 2026-12-14
    entry = next((r for r in rows if r["key"] == a.key), None)
    if not entry:
        sys.exit(f"board id '{a.key}' not in {src} ({len(rows)} rows)")
    print(json.dumps(packet(entry), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
