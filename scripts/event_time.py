"""Normalize explicit event times to US Central Time. Keep all storage in UTC.
Requires IANA tzdata; a fixed UTC-6 fallback would silently mislabel summer events.
"""
from __future__ import annotations
import datetime as dt
import re
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
UTC = dt.timezone.utc
ZONES = {a: ZoneInfo(z) for aliases,z in [
    (("ET","EST","EDT"),"America/New_York"),
    (("CT","CST","CDT"),"America/Chicago"),
    (("MT","MST","MDT"),"America/Denver"),
    (("PT","PST","PDT"),"America/Los_Angeles"),
    (("UTC","GMT"),"UTC")] for a in aliases}
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE = rf"(?:{MONTH}\s+\d{{1,2}}(?:,?\s+20\d{{2}})?|\d{{1,2}}/\d{{1,2}}/20\d{{2}}|20\d{{2}}-\d{{2}}-\d{{2}})"
CLOCK = r"(?P<clock>(?:0?[1-9]|1[0-2])(?::[0-5]\d)?\s*[AP]\.?M\.?)\s*(?P<zone>EDT|EST|ET|CDT|CST|CT|MDT|MST|MT|PDT|PST|PT|UTC|GMT)\b"
BEFORE = re.compile(rf"(?P<date>{DATE})(?P<sep>\s+(?:at\s+)?|\s*[-,]\s*|\s*\(\s*){CLOCK}",re.I)
AFTER = re.compile(rf"{CLOCK}(?P<sep>\s+)(?P<date>{DATE})",re.I)
ONLY = re.compile(rf"(?<![\w:]){CLOCK}",re.I)
DUP = re.compile(r"^(\s*\)?)\s+(EDT|EST|ET|CDT|CST|CT|MDT|MST|MT|PDT|PST|PT|UTC|GMT)\b",re.I)
MONTHS = {m.casefold(): i for i,m in enumerate(("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"),1)}

def _date(raw, reference):
    if not raw:
        return reference.date()
    if "/" in raw:
        return dt.datetime.strptime(raw,"%m/%d/%Y").date()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):
        return dt.date.fromisoformat(raw)
    m=re.fullmatch(r"([A-Za-z]+)\s+(\d{1,2})(?:,?\s+(20\d{2}))?",raw)
    if not m:
        raise ValueError("bad date")
    month,day,year=MONTHS[m[1][:3].casefold()],int(m[2]),m[3]
    if year:
        return dt.date(int(year),month,day)
    possible=[]
    for y in (reference.year-1,reference.year,reference.year+1):
        try:
            possible.append(dt.date(y,month,day))
        except ValueError:
            continue
    return min(possible,key=lambda d: abs((d-reference.date()).days))

def _instant(match, reference, trusted=False):
    zone_name=match["zone"].upper()
    zone=ZONES[zone_name]
    ref=reference.astimezone(zone)
    raw=match.groupdict().get("date")
    date=_date(raw,ref)
    clock=re.sub(r"[\s.]","",match["clock"]).upper()
    if ":" not in clock:
        clock=clock[:-2]+":00"+clock[-2:]
    t=dt.datetime.strptime(clock,"%I:%M%p").time()
    candidates=[]
    # For an undated, explicitly zoned clock, use the local reference day.
    # Only a verified event timestamp may resolve a nearby midnight rollover.
    dates=[date] if raw or not trusted else [date+dt.timedelta(days=n) for n in (-1,0,1)]
    for day in dates:
        naive=dt.datetime.combine(day,t)
        valid=[]
        for fold in (0,1):
            local=naive.replace(tzinfo=zone,fold=fold)
            instant=local.astimezone(UTC)
            if instant.astimezone(zone).replace(tzinfo=None)==naive and instant not in valid:
                valid.append(instant)
        if len(valid)>1:
            named=[v for v in valid if v.astimezone(zone).tzname()==zone_name]
            if len(named)==1:
                valid=named
            elif trusted:
                near=[v for v in valid if abs((v-reference).total_seconds())<=60]
                valid=near if len(near)==1 else []
            else:
                valid=[] # generic ET at fall-back is ambiguous; never guess
        candidates.extend(valid)
    if not candidates:
        return None
    return min(candidates,key=lambda v:abs((v-reference).total_seconds()))

def _matches(text):
    spans=[]
    for pattern in (BEFORE,AFTER,ONLY):
        for m in pattern.finditer(text):
            if not any(m.start()<end and m.end()>start for start,end,_ in spans):
                spans.append((m.start(),m.end(),m))
    return sorted(spans,key=lambda x:x[0])

def explicit_time(text, reference, *, dated_only=False, trusted=False):
    for _,_,m in _matches(text):
        if dated_only and not m.groupdict().get("date"):
            continue
        try:
            return _instant(m,reference,trusted)
        except (ValueError,KeyError):
            return None
    return None

def time_label(instant, include_date=False):
    local=instant.astimezone(CT)
    clock=local.strftime("%I:%M %p").lstrip("0")+" CT"
    return f"{local.strftime('%b')} {local.day} {clock}" if include_date else clock

def _format_date(raw, local):
    if "/" in raw: return local.strftime("%m/%d/%Y")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw): return local.strftime("%Y-%m-%d")
    with_year=bool(re.search(r"20\d{2}",raw))
    day=f"{local.day:02d}" if re.search(r"\b0\d\b",raw) else str(local.day)
    return f"{local.strftime('%b')} {day}"+(f", {local.year}" if with_year else "")

def normalize(text, reference, *, trusted=False):
    """Return label, changed-count, unresolved-count. Preserve punctuation and stream suffixes.
    Eastern standard/daylight tokens outside a fold are treated as regional provider
    labels (many providers incorrectly use EST all year). Explicit fold tokens disambiguate.
    """
    if not text or reference is None:
        return text,0,0
    out=[]; pos=changed=unresolved=0
    for start,end,m in _matches(text):
        if start<pos: continue
        out.append(text[pos:start])
        try: instant=_instant(m,reference,trusted)
        except (ValueError,KeyError): instant=None
        if instant is None:
            out.append(m.group()); unresolved+=1; pos=end; continue
        local=instant.astimezone(CT)
        raw=m.groupdict().get("date")
        clock=time_label(instant)
        if raw:
            date=_format_date(raw,local)
            sep=m["sep"]
            replacement=date+sep+clock if m.re is BEFORE else clock+sep+date
        else:
            replacement=clock
            if instant.astimezone(ZONES[m["zone"].upper()]).date()!=local.date():
                replacement=f"{local.strftime('%b')} {local.day} {clock}"
        dup=DUP.match(text[end:])
        if dup and ZONES[dup[2].upper()]==ZONES[m["zone"].upper()]:
            replacement+=dup[1].rstrip()
            end+=dup.end()
        changed+=int(replacement!=text[start:end])
        out.append(replacement); pos=end
    out.append(text[pos:])
    return "".join(out),changed,unresolved
