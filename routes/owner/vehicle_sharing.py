
# routes/owner/vehicle_sharing.py
from __future__ import annotations

import json, uuid, re
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, and_, text
from sqlalchemy.orm import Session

# bring in shared AWS + helpers from your module
from .auto_consulting import (
    s3_client,
    S3_BUCKET,
    AWS_REGION,          # <-- used to build short_url
    _ids_from_any,
    _build_key_from_doc,
)

from models import ConsultingVehicle, AutoConsultingDoc , Finance # type: ignore
from database import get_db  # type: ignore

share_router = APIRouter(prefix="/vehicles", tags=["Share"])

ONE_WEEK = 7 * 24 * 60 * 60  # 604800

# ---------- helpers ----------

def _presign_get_ttl(key: Optional[str], ttl: int) -> Optional[str]:
    if not key:
        return None
    return s3_client.generate_presigned_url(
        "get_object",
        Params={"Bucket": S3_BUCKET, "Key": key},
        ExpiresIn=min(ttl, ONE_WEEK),
        HttpMethod="GET",
    )

def _presigned_list_for_doc_ids_ttl(db: Session, ids: List[int], ttl: int) -> List[str]:
    if not ids:
        return []
    docs = db.query(AutoConsultingDoc).filter(AutoConsultingDoc.id.in_(ids)).all()
    by_id = {d.id: d for d in docs}
    out: List[str] = []
    for i in ids:  # preserve order from DB field
        d = by_id.get(i)
        if not d:
            continue
        key = _build_key_from_doc(d)
        url = _presign_get_ttl(key, ttl)
        if url:
            out.append(url)
    return out

def _derive_title(v: ConsultingVehicle) -> str:
    base = (getattr(v, "vehicle_name", None) or "").strip()
    mdl  = (getattr(v, "vehicle_model", None) or "").strip()
    if base and mdl and mdl.lower() not in base.lower():
        return f"{base} ({mdl})"
    return base or mdl or getattr(v, "vehicle_num", None) or f"Vehicle #{v.id}"

def _to_int(x: Any) -> Optional[int]:
    if x is None:
        return None
    if isinstance(x, Decimal):
        try:
            return int(x)
        except Exception:
            return int(float(x))
    try:
        return int(x)
    except Exception:
        return None

def _json_default(o):
    # safety for Decimal/datetime/etc
    if isinstance(o, Decimal):
        try:
            return int(o)
        except Exception:
            return float(o)
    if hasattr(o, "isoformat"):
        try:
            return o.isoformat()
        except Exception:
            pass
    return str(o)

def _slug(s: str, max_len: int = 40) -> str:
    s = s.lower().strip()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:max_len] or "finance"




def _get_finance_name(db: Session, finance_id: int) -> str:


        try:
            row = db.query(Finance).filter(Finance.finance_id==finance_id).first()
            name=row.name
            return name
        except Exception:
            return None


def _vehicle_to_share_dict(db: Session, v: ConsultingVehicle, ttl: int) -> Dict[str, Any]:
    pic_ids = _ids_from_any(getattr(v, "vehicle_pic", None))
    photos = _presigned_list_for_doc_ids_ttl(db, pic_ids, ttl)[:10]

    data = {
        "id": int(v.id),
        "vehicle_num": getattr(v, "vehicle_num", None),
        "vehicle_model": getattr(v, "vehicle_model", None),
        "vehicle_name": getattr(v, "vehicle_name", None),
        "kms": _to_int(getattr(v, "total_kms", None)),
        "price": _to_int(getattr(v, "buy_price", None)),
        "photos": photos,
        "thumb": photos[0] if photos else None,
    }
    data["title"] = _derive_title(v)
    return data

def _render_share_html(
    finance_name: str,
    title: str,
    vehicles_data: List[Dict[str, Any]],
    contact_phone: Optional[str],
    contact_whatsapp: Optional[str],
) -> str:
    """
    Clean HTML:
    - Header shows only Finverify.
    - Finance name displayed UNDER the H1 (subtitle), safe for long names.
    - No QR box, no "share this URL" input.
    - Back button behavior fixed via hash router (#list vs #/v/{id}).
    """
    data_json = json.dumps(vehicles_data, ensure_ascii=False, default=_json_default)
    phone = re.sub(r"[^\d+]", "", contact_phone or "+919999999999")
    wa    = re.sub(r"[^\d]", "", contact_whatsapp or "919999999999")
    year  = str(datetime.now().year)

    html_template = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>__TITLE__</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;800&display=swap" rel="stylesheet">
  <style>
    body { font-family: 'Inter', ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, 'Helvetica Neue', Arial; }
    .glass { background: rgba(255,255,255,0.75); backdrop-filter: blur(12px); }
  </style>
</head>
<body class="bg-gradient-to-br from-slate-50 to-slate-100 text-slate-900">
<header class="sticky top-0 z-40 glass border-b">
  <div class="max-w-6xl mx-auto px-4 py-3 flex items-center justify-between">
    <span class="font-extrabold text-xl tracking-tight">Finverify</span>
  </div>
</header>

<main id="app">
  <section class="max-w-6xl mx-auto px-4 pt-10 pb-4">
    <h1 class="text-3xl md:text-4xl font-extrabold tracking-tight">__TITLE__</h1>
    <div class="mt-1 text-slate-600 truncate" title="__FINANCE__">__FINANCE__</div>
    <p class="mt-2 text-slate-600">Click a vehicle to open details on the same page.</p>
  </section>

  <section class="max-w-6xl mx-auto px-4 pb-24">
    <div id="grid" class="grid gap-6 sm:grid-cols-2 lg:grid-cols-3"></div>
  </section>

  <div id="drawer" class="fixed inset-0 hidden">
    <div class="absolute inset-0 bg-black/50" onclick="closeDrawer(true)"></div>
    <div class="absolute right-0 top-0 h-full w-full md:w-[560px] bg-white shadow-2xl overflow-y-auto">
      <div class="p-4 border-b flex items-center justify-between">
        <h3 id="d-title" class="text-xl font-semibold">Title</h3>
        <button onclick="closeDrawer()" class="px-3 py-1.5 rounded-lg border">Back</button>
      </div>
      <div class="p-4">
        <div id="gallery" class="relative select-none"></div>
        <div class="mt-4 grid grid-cols-2 gap-3 text-sm" id="d-specs"></div>
      </div>
    </div>
  </div>
</main>

<script>
const vehicles = __DATA__;

// --- routing: #list (grid) or #/v/{id} (drawer) ---
function ensureListStateOnLoad(){
  if (!location.hash) {
    history.replaceState(null, '', '#list'); // base state so Back stays in-page
  }
}

function goToList(){
  if (location.hash !== '#list') {
    location.hash = '#list';
  } else {
    // already #list, just make sure drawer is closed
    document.getElementById('drawer').classList.add('hidden');
  }
}

function openV(id){
  // just change hash; hashchange handler will render
  location.hash = `#/v/${id}`;
  return false; // prevent default <a>
}

function closeDrawer(force){ // force=true means called from overlay click/hashchange
  document.getElementById('drawer').classList.add('hidden');
  if (!force) goToList();
}

function handleHash(){
  const h = location.hash || '#list';
  if (h === '#list') {
    document.getElementById('drawer').classList.add('hidden');
    return;
  }
  const m = h.match(/^#\/v\/(\d+)$/);
  if (m) {
    const id = m[1];
    const v = vehicles.find(b => String(b.id) === id);
    if (!v) { goToList(); return; }
    document.getElementById('d-title').innerText = v.title || '';
    document.getElementById('d-specs').innerHTML = `
      ${v.kms ? `<div class="p-3 rounded-xl bg-slate-50">KMs: <strong>${v.kms}</strong></div>` : ''}
      ${v.vehicle_num ? `<div class="p-3 rounded-xl bg-slate-50">Reg No: <strong>${v.vehicle_num}</strong></div>` : ''}
      ${v.vehicle_model ? `<div class="p-3 rounded-xl bg-slate-50">Model: <strong>${v.vehicle_model}</strong></div>` : ''}
      ${v.vehicle_name ? `<div class="p-3 rounded-xl bg-slate-50">Name: <strong>${v.vehicle_name}</strong></div>` : ''}
    `;
    gallery(document.getElementById('gallery'), v.photos || []);
    document.getElementById('drawer').classList.remove('hidden');
  }
}

window.addEventListener('hashchange', handleHash);

// --- UI builders ---
function card(v){
  const price = v.price ? `<span class="px-2 py-1 text-xs rounded-full bg-slate-100">₹${(v.price).toLocaleString()}</span>` : '';
  const kms   = v.kms ? `<span class="px-2 py-1 rounded bg-slate-50">${v.kms} km</span>` : '';
  const reg   = v.vehicle_num ? `<span class="px-2 py-1 rounded bg-slate-50">${v.vehicle_num}</span>` : '';
  const img   = v.thumb || (v.photos && v.photos[0]) || 'https://placehold.co/1200x600?text=No+Photo';
  const model = v.vehicle_model || '';
  return `
    <div class="group bg-white rounded-2xl shadow hover:shadow-2xl transition overflow-hidden border">
      <a href="#/v/${v.id}" onclick="return openV(${v.id})">
        <img class="h-48 w-full object-cover" src="${img}" alt="${v.title}">
      </a>
      <div class="p-5">
        <div class="flex items-center justify-between">
          <h3 class="text-lg font-semibold"><a href="#/v/${v.id}" onclick="return openV(${v.id})">${v.title}</a></h3>
          ${price}
        </div>
        <p class="text-sm text-slate-600 mt-1">${model}</p>
        <div class="mt-2 flex items-center gap-2 text-xs text-slate-500">${kms}${reg}</div>
        <div class="mt-4">
          <a href="#/v/${v.id}" onclick="return openV(${v.id})" class="px-3 py-1.5 rounded-lg border hover:bg-slate-50">View details</a>
        </div>
      </div>
    </div>`;
}

function renderGrid(){
  const wrap = document.getElementById('grid');
  wrap.innerHTML = vehicles.map(card).join('');
}

function gallery(el, imgs){
  if(!imgs || !imgs.length){
    el.innerHTML = `<div class="relative h-72 rounded-2xl overflow-hidden border shadow flex items-center justify-center text-slate-400">No photos</div>`;
    return;
  }
  el.innerHTML = `<div class="relative h-72 rounded-2xl overflow-hidden border shadow">
    <img id="g-main" src="${imgs[0]}" class="absolute inset-0 w-full h-full object-cover"/>
    <button id="g-prev" class="absolute left-2 top-1/2 -translate-y-1/2 bg-white/80 hover:bg-white px-3 py-1.5 rounded-full shadow">‹</button>
    <button id="g-next" class="absolute right-2 top-1/2 -translate-y-1/2 bg-white/80 hover:bg-white px-3 py-1.5 rounded-full shadow">›</button>
  </div>
  <div class="mt-3 grid grid-cols-6 gap-2">
    ${imgs.map((src,i)=>`<img data-i="${i}" src="${src}" class="h-16 w-full object-cover rounded-lg border cursor-pointer">`).join('')}
  </div>`;
  let idx = 0;
  const main = el.querySelector('#g-main');
  el.querySelector('#g-prev').onclick = ()=>{ idx = (idx-1+imgs.length)%imgs.length; main.src = imgs[idx]; };
  el.querySelector('#g-next').onclick = ()=>{ idx = (idx+1)%imgs.length; main.src = imgs[idx]; };
  el.querySelectorAll('img[data-i]').forEach(t=>t.onclick = ()=>{ idx = +t.dataset.i; main.src = imgs[idx]; });
}

// boot
function boot(){
  ensureListStateOnLoad();
  renderGrid();
  handleHash();
}
document.addEventListener('DOMContentLoaded', boot);
</script>

<footer class="mt-16 border-t">
  <div class="max-w-6xl mx-auto px-4 py-10 text-sm text-slate-500">
    <div class="flex items-center justify-between">
      <div>© __YEAR__ Finverify</div>
      <div class="truncate" title="__FINANCE__">__FINANCE__</div>
    </div>
  </div>
</footer>
</body>
</html>"""

    return (
        html_template
        .replace("__TITLE__", title)
        .replace("__DATA__", data_json)
        .replace("__PHONE__", phone)
        .replace("__WA__", wa)
        .replace("__YEAR__", year)
        .replace("__FINANCE__", finance_name)
    )

# ---------- schema ----------

class ShareIn(BaseModel):
    finance_id: int
    vehicle_ids: Optional[List[int]] = None
    # Filtering options
    status: Optional[str] = None  # 'unsold' to share only unsold vehicles
    max_price: Optional[int] = None  # Maximum buying price filter
    min_price: Optional[int] = None  # Minimum buying price filter
    vehicle_name: Optional[str] = None  # Single brand/vehicle name filter (legacy)
    vehicle_names: Optional[List[str]] = None  # Multiple brands filter
    # Display options
    title: Optional[str] = "Available Vehicles"
    contact_phone: Optional[str] = None
    contact_whatsapp: Optional[str] = None
    ttl_days: Optional[int] = 7  # clamp to 7

# ---------- endpoint ----------

@share_router.post("/share")
def share_catalog(payload: ShareIn, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Create static HTML, upload to S3 (private), return:
      - long presigned 'share_url' (1 week)
      - short public 'short_url' that redirects to the presigned one

    Supports filtering by:
      - status: 'unsold' to share only unsold vehicles
      - max_price/min_price: price range filter (based on buy_price)
      - vehicle_name: brand/vehicle name filter
      - vehicle_ids: specific vehicle IDs to share
    """
    ttl = max(1, min(int(payload.ttl_days or 7), 7)) * 24 * 60 * 60

    # Build dynamic conditions based on filters
    conditions = [ConsultingVehicle.finance_id == payload.finance_id]

    # Filter by specific vehicle IDs
    if payload.vehicle_ids:
        conditions.append(ConsultingVehicle.id.in_(payload.vehicle_ids))

    # Filter by status (unsold/sold)
    if payload.status:
        conditions.append(ConsultingVehicle.status == payload.status)

    # Filter by price range
    if payload.max_price is not None:
        conditions.append(ConsultingVehicle.buy_price <= payload.max_price)
    if payload.min_price is not None:
        conditions.append(ConsultingVehicle.buy_price >= payload.min_price)

    # Filter by brand/vehicle name(s)
    if payload.vehicle_names and len(payload.vehicle_names) > 0:
        # Multiple brands filter
        conditions.append(ConsultingVehicle.vehicle_name.in_(payload.vehicle_names))
    elif payload.vehicle_name:
        # Single brand filter (legacy support)
        conditions.append(ConsultingVehicle.vehicle_name == payload.vehicle_name)

    rows = db.scalars(
        select(ConsultingVehicle)
        .where(and_(*conditions))
        .order_by(
            ConsultingVehicle.bought_date.is_(None),
            ConsultingVehicle.bought_date.desc(),
            ConsultingVehicle.id.desc(),
        )
    ).all()

    if not rows:
        raise HTTPException(404, "No vehicles found for the requested inputs")

    vehicles_data = [_vehicle_to_share_dict(db, v, ttl) for v in rows]
    finance_name = _get_finance_name(db, payload.finance_id)

    html = _render_share_html(
        finance_name=finance_name,
        title=payload.title or "Available Vehicles",
        vehicles_data=vehicles_data,
        contact_phone=payload.contact_phone,
        contact_whatsapp=payload.contact_whatsapp,
    )

    # short, readable object key for the (private) main HTML
    slug = _slug(finance_name)
    code = uuid.uuid4().hex[:4]
    key = f"shares/{slug}/list-{datetime.now():%y%m%d}-{code}.html"

    # upload the private main HTML
    s3_client.put_object(
        Bucket=S3_BUCKET,
        Key=key,
        Body=html.encode("utf-8"),
        ContentType="text/html; charset=utf-8",
        CacheControl="no-store",
    )

    # presign main HTML (valid 1 week)
    share_url = _presign_get_ttl(key, ONE_WEEK)

    # -------- short public wrapper --------
    # Tiny HTML that redirects to the presigned URL; very short path.
    # NOTE: For this to be publicly readable, your bucket must allow public read on the 's/' prefix
    # via ACL or (preferred) a bucket policy / CloudFront.
    short_code = uuid.uuid4().hex[:4]
    short_key = f"s/{slug}/{short_code}.html"
    wrapper = f"""<!doctype html><meta charset="utf-8">
<title>Opening…</title>
<meta http-equiv="refresh" content="0;url={share_url}">
<a href="{share_url}">Open catalog</a>"""

    # Try to make it public-read (if ACLs are disabled on your bucket, use a bucket policy instead)
    try:
        s3_client.put_object(
            Bucket=S3_BUCKET,
            Key=short_key,
            Body=wrapper.encode("utf-8"),
            ContentType="text/html; charset=utf-8",
            CacheControl="no-store",
            ACL="public-read",  # remove if bucket uses bucket-owner-enforced ACLs; use bucket policy instead
        )
    except Exception:
        # fallback without ACL; requires bucket policy to allow public read
        s3_client.put_object(
            Bucket=S3_BUCKET,
            Key=short_key,
            Body=wrapper.encode("utf-8"),
            ContentType="text/html; charset=utf-8",
            CacheControl="no-store",
        )

    short_url = f"https://{S3_BUCKET}.s3.{AWS_REGION}.amazonaws.com/{short_key}"

    return {
        "status": 200,
        "count": len(vehicles_data),
        "share_url": share_url  
    }
