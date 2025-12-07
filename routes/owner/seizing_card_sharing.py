# seizing_card.py
from __future__ import annotations

import json, uuid, re
from datetime import datetime, date
from decimal import Decimal
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session, joinedload

# Reuse your existing AWS/S3 + helpers
from .auto_consulting import (
    s3_client,
    S3_BUCKET,
    _build_key_from_doc,
)

# DB models (adjust paths if needed)
from models import (
    Customer, Guarantor, Address, Vehicle, AutoConsultingDoc,
    Loan, LoanSchedule, ScheduleStatus,
)
from database import get_db

seize_router = APIRouter(prefix="/seizing", tags=["Seizing Card"])
ONE_WEEK = 7 * 24 * 60 * 60  # 604800


# ---------------- S3 helpers ----------------
def _presign_get_ttl(key: Optional[str], ttl_seconds: int) -> Optional[str]:
    if not key:
        return None
    return s3_client.generate_presigned_url(
        "get_object",
        Params={"Bucket": S3_BUCKET, "Key": key},
        ExpiresIn=max(60, min(ttl_seconds, ONE_WEEK)),
        HttpMethod="GET",
    )


def _ids_from_any(x) -> List[int]:
    import json as _json
    if x is None:
        return []
    if isinstance(x, int):
        return [x]
    if isinstance(x, (list, tuple, set)):
        out = []
        for v in x:
            try:
                out.append(int(v))
            except Exception:
                pass
        return out
    if isinstance(x, dict):
        if "ids" in x and isinstance(x["ids"], (list, tuple, set)):
            return _ids_from_any(x["ids"])
        out = []
        for v in x.values():
            try:
                out.append(int(v))
            except Exception:
                pass
        return out
    if isinstance(x, str):
        s = x.strip()
        if not s:
            return []
        if s.startswith("[") or s.startswith("{"):
            try:
                return _ids_from_any(_json.loads(s))
            except Exception:
                return []
        parts = [p.strip() for p in s.split(",") if p.strip()]
        out = []
        for p in parts:
            try:
                out.append(int(p))
            except Exception:
                pass
        return out
    return []


def _presigned_list_for_doc_ids_ttl(db: Session, ids: List[int], ttl_seconds: int) -> List[str]:
    if not ids:
        return []
    docs = db.query(AutoConsultingDoc).filter(AutoConsultingDoc.id.in_(ids)).all()
    by_id = {d.id: d for d in docs}
    out: List[str] = []
    for i in ids:  # preserve incoming order
        d = by_id.get(i)
        if not d:
            continue
        key = _build_key_from_doc(d)
        url = _presign_get_ttl(key, ttl_seconds)
        if url:
            out.append(url)
    return out


# -------------- misc helpers --------------
def _to_float(x: Any) -> float:
    if x is None:
        return 0.0
    if isinstance(x, Decimal):
        try:
            return float(x)
        except Exception:
            return 0.0
    try:
        return float(x)
    except Exception:
        return 0.0


def _json_default(o):
    if isinstance(o, Decimal):
        try:
            return float(o)
        except Exception:
            return 0.0
    if hasattr(o, "isoformat"):
        try:
            return o.isoformat()
        except Exception:
            pass
    return str(o)


def _slug(s: str, max_len: int = 40) -> str:
    s = (s or "").lower().strip()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:max_len] or "card"


def _addr_str(a: Optional[Address]) -> str:
    if not a:
        return ""
    parts = [a.line1, a.line2, a.city, a.state, a.pincode]
    return ", ".join([str(p) for p in parts if p])


# ---------------- Pydantic models ----------------
class LoanMetaOut(BaseModel):
    emi_amount: float
    emis_total: int
    paid_months: int
    paid_amount: float
    paid_penalty_total: float
    loan_amount: float
    pending_dues: int              # count of due instalments up to today


class DuesSummaryOut(BaseModel):
    emi_arrears: float             # will be SHOWN as "Pending Amount"
    penalty_due: float
    field_visit: float = 0.0
    total_due: float


class SeizingPreviewIn(BaseModel):
    finance_id: int
    customer_id: int
    loan_id: int


class PaidRow(BaseModel):
    date: str
    pi_paid: float = 0
    penalty_paid: float = 0
    due_number: Optional[int] = None  # 1..N by ascending schedule_id


class SeizingShareOverrideIn(BaseModel):
    finance_id: int
    customer_id: int
    loan_id: int
    title: Optional[str] = "Seizing Card"
    ttl_days: Optional[int] = 7
    loan_meta: LoanMetaOut
    dues_summary: DuesSummaryOut
    paid_rows: Optional[List[PaidRow]] = None


# ---------------- HTML renderer ----------------

def _render_html(
    *,
    title: str,
    client: Dict[str, Any],
    guarantor: Optional[Dict[str, Any]],
    loan_meta: Dict[str, Any],
    dues_summary: Dict[str, Any],
    paid_rows: List[Dict[str, Any]],
    vehicle: Optional[Dict[str, Any]],
    vehicle_photos: List[str],
    vehicles_all: Optional[List[Dict[str, Any]]] = None,  # keeps your param
) -> str:
    # Build JS boot data (vehicles list included)
    data = {
        "paid_rows": paid_rows,
        "veh_photos": vehicle_photos,  # legacy (used if vehicles_all not supplied)
        "vehicles": vehicles_all or ([] if vehicle is None else [{
            "vehicle_name": (vehicle or {}).get("vehicle_name", ""),
            "vehicle_model": (vehicle or {}).get("vehicle_model", ""),
            "registration_no": (vehicle or {}).get("registration_no", ""),
            "colour": (vehicle or {}).get("colour", ""),
            "photos": vehicle_photos or [],
        }]),
    }
    data_json = json.dumps(data, ensure_ascii=False, default=_json_default)

    client_img = (client.get("photo") or [""])[0] or "https://placehold.co/240x240?text=Client"
    guar_img   = ((guarantor or {}).get("photo") or [""])[0] or "https://placehold.co/240x240?text=Guarantor"

    html = rf"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;800&display=swap" rel="stylesheet">
  <style>
    body {{ font-family: 'Inter', ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, 'Helvetica Neue', Arial; }}
    @media print {{
      @page {{ size: A4; margin: 12mm; }}
      header, #actions, .no-print {{ display: none !important; }}
      .page {{ box-shadow: none !important; }}
    }}
    /* Horizontal scroller with snap */
    .hscroll {{ overflow-x:auto; -webkit-overflow-scrolling:touch; scroll-snap-type:x mandatory; }}
    .snap    {{ scroll-snap-align:start; }}
  </style>
</head>
<body class="bg-slate-100 text-slate-900">
<header class="sticky top-0 z-40 border-b bg-white/80 backdrop-blur">
  <div class="max-w-6xl mx-auto px-4 py-3 flex items-center justify-between">
    <div class="flex items-center gap-3">
      <div class="w-8 h-8 rounded-xl bg-indigo-600"></div>
      <span class="font-extrabold text-lg">Finverify</span>
      <span class="badge ml-3 px-3 py-1 rounded-full text-xs bg-slate-900 text-white">{title}</span>
    </div>
    <div class="flex items-center gap-2">
      <button onclick="window.print()" class="px-3 py-1.5 rounded-lg bg-indigo-600 text-white text-sm">Print / PDF</button>
    </div>
  </div>
</header>

<main class="max-w-6xl mx-auto px-4 py-6">
  <div class="page bg-white rounded-2xl shadow overflow-hidden border">
    <div class="p-6 space-y-6 border-b">

      <!-- Customer / Guarantor with bold headers above photos -->
      <div class="grid md:grid-cols-2 gap-6 items-start">
        <div>
          <div class="font-bold text-lg mb-2">Customer</div>
          <div class="flex items-center gap-4">
            <img src="{client_img}" class="w-28 h-28 md:w-32 md:h-32 object-cover rounded-xl border cursor-pointer" onclick="openSingleImage('{client_img}')">
            <div>
              <div class="text-2xl font-extrabold">{client.get('name','')}</div>
              <div class="text-sm text-slate-600">{client.get('mobile','')}</div>
              <div class="text-xs text-slate-500 mt-1">{client.get('address','')}</div>
            </div>
          </div>
        </div>
        <div>
          <div class="font-bold text-lg mb-2">Guarantor</div>
          <div class="flex items-center gap-4">
            <img src="{guar_img}" class="w-28 h-28 md:w-32 md:h-32 object-cover rounded-xl border cursor-pointer" onclick="openSingleImage('{guar_img}')">
            <div>
              <div class="text-xl font-bold">{(guarantor or {}).get('name','')}</div>
              <div class="text-sm text-slate-600">{(guarantor or {}).get('mobile','')}</div>
              <div class="text-xs text-slate-500 mt-1">{(guarantor or {}).get('address','')}</div>
            </div>
          </div>
        </div>
      </div>

      <!-- Loan & Dues -->
      <section class="border rounded-xl p-4">
        <h3 class="font-semibold text-lg mb-2">Loan & Dues</h3>
        <div class="grid sm:grid-cols-2 lg:grid-cols-3 gap-3 text-sm">
          <div class="p-3 rounded-lg bg-slate-50">Loan Amount: <strong>₹{int(round(loan_meta.get('loan_amount',0)))}</strong></div>
          <div class="p-3 rounded-lg bg-slate-50">EMI / Month: <strong>₹{int(round(loan_meta.get('emi_amount',0)))}</strong></div>
          <div class="p-3 rounded-lg bg-slate-50">Total Months: <strong>{loan_meta.get('emis_total',0)}</strong></div>
          <div class="p-3 rounded-lg bg-slate-50">Paid Months: <strong>{loan_meta.get('paid_months',0)}</strong></div>
          <div class="p-3 rounded-lg bg-slate-50">Paid Amount (P+I): <strong>₹{int(round(loan_meta.get('paid_amount',0)))}</strong></div>
          <div class="p-3 rounded-lg bg-rose-50 border border-rose-200 ring-1 ring-rose-200">
            <span class="font-semibold">Pending Dues (count)</span>:
            <strong>{loan_meta.get('pending_dues',0)}</strong>
          </div>
        </div>
        <div class="mt-4 grid sm:grid-cols-2 lg:grid-cols-4 gap-3 text-sm">
          <div class="p-3 rounded-lg bg-orange-50 border border-orange-200">
            Pending Amount
            <div class="text-lg font-bold">₹{int(round(dues_summary.get('emi_arrears',0)))}</div>
          </div>
          <div class="p-3 rounded-lg bg-amber-50 border border-amber-200">
            Penalty Charges
            <div class="text-lg font-bold">₹{int(round(dues_summary.get('penalty_due',0)))}</div>
          </div>
          <div class="p-3 rounded-lg bg-slate-50 border">
            Field Visit
            <div class="text-lg font-bold">₹{int(round(dues_summary.get('field_visit',0)))}</div>
          </div>
          <div class="p-3 rounded-lg bg-emerald-100 border border-emerald-300">
            <span class="font-semibold">Total Due</span>
            <div class="text-xl font-extrabold">₹{int(round(dues_summary.get('total_due',0)))}</div>
          </div>
        </div>
      </section>

      <!-- Vehicles: horizontal, bigger cards, show max 3 thumbs, dots indicator -->
      <section class="border rounded-xl p-4">
        <h3 class="font-semibold text-lg mb-3">Vehicles</h3>
        <div id="veh-list" class="hscroll flex gap-4 pb-2"></div>
        <div id="veh-dots" class="mt-3 flex justify-center gap-2"></div>
      </section>

      <!-- Due Section (scrollable) -->
      <section class="border rounded-xl p-4">
        <h3 class="font-semibold text-lg mb-2">Due Section</h3>
        <div class="max-h-96 overflow-y-auto">
          <div id="paid-list" class="space-y-2"></div>
        </div>
        <div class="mt-3 text-xs text-slate-500">Each card: Due No • Paid Date • (Paid P+I & Penalty side by side)</div>
      </section>
    </div>
  </div>

  <div id="actions" class="mt-6 flex flex-wrap items-center gap-3 no-print">
    <button class="px-4 py-2 rounded-xl bg-slate-700 text-white" onclick="window.print()">Print / Save PDF</button>
  </div>
</main>

<!-- Fullscreen viewer (close near image + click outside closes) -->
<div id="viewer" class="hidden fixed inset-0 bg-black/80 z-50">
  <div id="viewer-backdrop" class="absolute inset-0"></div>
  <div class="w-full h-full grid place-items-center p-4 relative">
    <img id="v-img" class="w-full max-w-5xl max-h-[85vh] object-contain rounded-xl shadow-2xl" src="" alt="">
    <button id="v-close" class="absolute top-3 right-3 px-3 py-1.5 rounded-md bg-white/95 shadow">Close</button>
    <button id="v-prev"  class="absolute left-3 top-1/2 -translate-y-1/2 px-3 py-1.5 rounded-md bg-white/95 shadow">‹</button>
    <button id="v-next"  class="absolute right-3 top-1/2 -translate-y-1/2 px-3 py-1.5 rounded-md bg-white/95 shadow">›</button>
  </div>
</div>

<script>
const DATA = {data_json};

// ---------- MONEY ----------
function money(n) {{
  n = Math.round(n || 0);
  return '₹' + n.toLocaleString();
}}

// ---------- DUE SECTION ----------
function renderPaid() {{
  const wrap = document.getElementById('paid-list');
  if (!DATA.paid_rows || !DATA.paid_rows.length) {{
    wrap.innerHTML = '<div class="text-sm text-slate-500">No payments found.</div>';
    return;
  }}
  wrap.innerHTML = DATA.paid_rows.map(r => `
    <div class="p-3 border rounded-lg">
      <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1">
        <div class="text-sm"><span class="text-slate-500">Due No:</span> <strong>${{r.due_number ?? '-'}}</strong></div>
        <div class="text-sm"><span class="text-slate-500">Paid Date:</span> <strong>${{r.date}}</strong></div>
      </div>
      <div class="mt-2 grid grid-cols-2 gap-2">
        <div class="text-sm"><span class="text-slate-500">Paid (P+I):</span> <strong>${{money(r.pi_paid)}}</strong></div>
        <div class="text-sm"><span class="text-slate-500">Penalty:</span> <strong>${{money(r.penalty_paid)}}</strong></div>
      </div>
    </div>
  `).join('');
}}

// ---------- VEHICLES ----------
function vehicleCard(v, idx) {{
  // show max 3 thumbs on card; show +N overlay on the 3rd if more
  const thumbs = (v.photos || []).slice(0, 3);
  const more = Math.max(0, (v.photos || []).length - 3);

  return `
    <div class="snap min-w-[340px] max-w-[420px] w-[88vw] sm:w-[400px] border rounded-2xl p-5 bg-white shadow">
      <div class="grid grid-cols-2 gap-3 text-sm">
        <div class="p-2 rounded-lg bg-slate-50">Name: <strong>${{v.vehicle_name || ''}}</strong></div>
        <div class="p-2 rounded-lg bg-slate-50">Model: <strong>${{v.vehicle_model || ''}}</strong></div>
        <div class="p-2 rounded-lg bg-slate-50">Reg#: <strong>${{v.registration_no || ''}}</strong></div>
        <div class="p-2 rounded-lg bg-slate-50">Color: <strong>${{v.colour || ''}}</strong></div>
      </div>

      <div class="mt-4 grid grid-cols-3 gap-3">
        ${{ thumbs.map((src, pidx) => `
          <div class="relative">
            <img src="${{src}}" class="h-28 w-full object-cover rounded-lg border shadow cursor-pointer"
                 onclick="openGallery(${{idx}}, ${{pidx}})" alt="v${{idx}}-p${{pidx}}">
            ${{ (pidx === 2 && more > 0) ? `
              <div class="absolute inset-0 bg-black/40 rounded-lg grid place-items-center text-white text-sm font-semibold pointer-events-none">
                +${{more}}
              </div>` : '' }}
          </div>
        `).join('') || '<div class="col-span-3 text-sm text-slate-500">No photos</div>' }}
      </div>
    </div>`;
}}

function renderVehicles() {{
  const list = DATA.vehicles || [];
  const wrap = document.getElementById('veh-list');
  if (!list.length) {{
    wrap.innerHTML = '<div class="text-sm text-slate-500">No vehicles found</div>';
    document.getElementById('veh-dots').innerHTML = '';
    return;
  }}
  wrap.innerHTML = list.map((v, i) => vehicleCard(v, i)).join('');
  renderDots(0);
  // update active dot based on scroll position
  let ticking = false;
  wrap.addEventListener('scroll', () => {{
    if (!ticking) {{
      window.requestAnimationFrame(() => {{
        updateActiveDot();
        ticking = false;
      }});
      ticking = true;
    }}
  }});
}}

function renderDots(activeIdx) {{
  const list = DATA.vehicles || [];
  const dots = document.getElementById('veh-dots');
  dots.innerHTML = list.map((_, i) => `
    <button class="w-2.5 h-2.5 rounded-full ${{
      i === activeIdx ? 'bg-slate-900' : 'bg-slate-300'
    }}" aria-label="Vehicle ${{i+1}}" onclick="scrollToVehicle(${{i}})"></button>
  `).join('');
}}

function updateActiveDot() {{
  const wrap = document.getElementById('veh-list');
  const cards = Array.from(wrap.children);
  if (!cards.length) return;
  const center = wrap.scrollLeft + wrap.clientWidth / 2;
  let bestIdx = 0;
  let bestDist = Infinity;
  cards.forEach((el, i) => {{
    const rectLeft = el.offsetLeft + el.clientWidth / 2;
    const dist = Math.abs(center - rectLeft);
    if (dist < bestDist) {{ bestDist = dist; bestIdx = i; }}
  }});
  renderDots(bestIdx);
}}

function scrollToVehicle(i) {{
  const wrap = document.getElementById('veh-list');
  const card = wrap.children[i];
  if (!card) return;
  wrap.scrollTo({{ left: card.offsetLeft, behavior: 'smooth' }});
}}

// ---------- FULLSCREEN VIEWER (per-vehicle photos) ----------
let currentV = 0, currentP = 0;

function openGallery(vIdx, pIdx) {{
  const list = DATA.vehicles || [];
  if (!list.length) return;
  currentV = Math.max(0, Math.min(vIdx, list.length-1));
  const photos = (list[currentV].photos || []);
  if (!photos.length) return;
  currentP = Math.max(0, Math.min(pIdx, photos.length-1));
  const v = document.getElementById('viewer');
  const img = document.getElementById('v-img');
  img.src = photos[currentP];
  v.classList.remove('hidden');
}}

function galleryPrev() {{
  const list = DATA.vehicles || [];
  const photos = (list[currentV] && list[currentV].photos) || [];
  if (!photos.length) return;
  currentP = (currentP - 1 + photos.length) % photos.length;
  document.getElementById('v-img').src = photos[currentP];
}}

function galleryNext() {{
  const list = DATA.vehicles || [];
  const photos = (list[currentV] && list[currentV].photos) || [];
  if (!photos.length) return;
  currentP = (currentP + 1) % photos.length;
  document.getElementById('v-img').src = photos[currentP];
}}

function closeViewer() {{
  document.getElementById('viewer').classList.add('hidden');
}}

(function() {{
  const v = document.getElementById('viewer');
  // click outside image closes
  document.getElementById('viewer-backdrop').addEventListener('click', closeViewer);
  document.getElementById('v-close').onclick = closeViewer;
  document.getElementById('v-prev').onclick = galleryPrev;
  document.getElementById('v-next').onclick = galleryNext;
  // swipe support
  let startX=0;
  v.addEventListener('touchstart', e => {{ startX = e.changedTouches[0].screenX; }});
  v.addEventListener('touchend', e => {{
    const delta = e.changedTouches[0].screenX - startX;
    if (Math.abs(delta) > 40) {{ if (delta > 0) galleryPrev(); else galleryNext(); }}
  }});
  // ESC closes
  document.addEventListener('keydown', e => {{ if (e.key === 'Escape') closeViewer(); }});
}})();

// ---------- SINGLE IMAGE VIEWER (customer/guarantor) ----------
function openSingleImage(src) {{
  const z = document.createElement('div');
  z.className = "fixed inset-0 bg-black/70 grid place-items-center p-4 z-50";
  z.innerHTML = `<div class="relative max-w-4xl w-full">
    <img src="${{src}}" class="w-full max-h-[85vh] object-contain rounded-xl shadow-2xl">
    <button class="absolute top-3 right-3 px-3 py-1.5 rounded-md bg-white/95 shadow"
            onclick="this.closest('.fixed').remove()">Close</button>
  </div>`;
  // click outside closes
  z.addEventListener('click', (e) => {{ if (e.target === z) z.remove(); }});
  document.body.appendChild(z);
}}

// init
renderPaid();
renderVehicles();
</script>
</body>
</html>"""
    return html



# ---------------- PREVIEW API (compute only) ----------------
@seize_router.post("/preview")
def preview_seizing_card(payload: SeizingPreviewIn, db: Session = Depends(get_db)) -> Dict[str, Any]:
    loan: Loan | None = db.query(Loan).filter(Loan.loan_id == payload.loan_id).first()
    if not loan:
        raise HTTPException(404, "Loan not found")

    # schedules
    sched_rows: List[LoanSchedule] = (
        db.query(LoanSchedule)
        .filter(LoanSchedule.loan_id == payload.loan_id)
        .order_by(LoanSchedule.schedule_id)
        .all()
    )
    if not sched_rows:
        raise HTTPException(404, "No schedules for the loan")

    first = sched_rows[0]
    emi_amount = _to_float(getattr(loan, "emi_amount", None)) or (
        _to_float(first.principal_due) + _to_float(first.interest_due)
    )
    emis_total = len(sched_rows)
    loan_amount = _to_float(getattr(loan, "loan_amount", None))

    # paid
    paid = [
        s for s in sched_rows
        if (s.paid_date is not None) or (s.status and s.status != ScheduleStatus.pending)
    ]
    paid_months = len(paid)
    paid_amount = sum((_to_float(s.principal_paid) + _to_float(s.interest_paid)) for s in paid)
    paid_penalty_total = sum(_to_float(s.penalty) for s in paid)

    # arrears & penalty due up-to-today
    today_ = date.today()
    arrear_schedules = [
        s for s in sched_rows
        if (s.due_date and s.due_date <= today_ and (s.status in (None, ScheduleStatus.pending, ScheduleStatus.overdue)))
    ]
    emi_arrears = sum((_to_float(s.principal_due) + _to_float(s.interest_due)) for s in arrear_schedules)
    penalty_due = sum(
        _to_float(s.penalty)
        for s in sched_rows
        if (s.paid_date is None and (s.status in (None, ScheduleStatus.pending, ScheduleStatus.overdue)))
    )

    pending_dues = len(arrear_schedules)
    field_visit = 0.0
    total_due = emi_arrears + penalty_due + field_visit

    loan_meta = LoanMetaOut(
        emi_amount=emi_amount,
        emis_total=emis_total,
        paid_months=paid_months,
        paid_amount=paid_amount,
        paid_penalty_total=paid_penalty_total,
        loan_amount=loan_amount,
        pending_dues=pending_dues,
    )
    dues_summary = DuesSummaryOut(
        emi_arrears=emi_arrears,  # displayed as "Pending Amount"
        penalty_due=penalty_due,
        field_visit=field_visit,
        total_due=total_due,
    )
    return {
        "status": 200,
        "loan_meta": loan_meta.model_dump(),
        "dues_summary": dues_summary.model_dump(),
    }


# ---------------- SHARE API (trust client edits, render) ----------------
@seize_router.post("/share")
def share_seizing_card_override(payload: SeizingShareOverrideIn, request: Request, db: Session = Depends(get_db)) -> Dict[str, Any]:
    ttl_days = max(1, min(int(payload.ttl_days or 7), 7))
    ttl_seconds = ttl_days * 24 * 60 * 60

    # Entities for names/phones/photos/vehicle
    cust: Customer | None = (
        db.query(Customer)
        .options(joinedload(Customer.guarantor).joinedload(Guarantor.address))
        .filter(Customer.customer_id == payload.customer_id)
        .first()
    )
    if not cust:
        raise HTTPException(404, "Customer not found")

    loan: Loan | None = db.query(Loan).filter(Loan.loan_id == payload.loan_id).first()
    if not loan:
        raise HTTPException(404, "Loan not found")

    client_photos = _presigned_list_for_doc_ids_ttl(db, _ids_from_any(getattr(loan, "client_pic", None)), ttl_seconds)
    guarant_photos = _presigned_list_for_doc_ids_ttl(db, _ids_from_any(getattr(loan, "guarantor_pic", None)), ttl_seconds)
    # loan-level vehicle photos (fallback)
    loan_veh_photos = _presigned_list_for_doc_ids_ttl(db, _ids_from_any(getattr(loan, "vehicle_pic", None)), ttl_seconds)

    # safer address (use address_id)
    address_str = _addr_str(db.get(Address, cust.address_id)) if getattr(cust, "address_id", None) else ""
    client_block = {
        "name": cust.full_name or "",
        "mobile": (cust.phones[0].phone_no if getattr(cust, "phones", []) else ""),
        "address": address_str,
        "photo": client_photos,
    }
    guarant_block = None
    if cust.guarantor:
        guarant_block = {
            "name": cust.guarantor.full_name or "",
            "mobile": cust.guarantor.phone_no or "",
            "address": _addr_str(cust.guarantor.address),
            "photo": guarant_photos,
        }

    # --- Vehicles: gather ALL vehicles for the customer (keep order) ---
    vehicles_all: List[Dict[str, Any]] = []
    veh_ids: List[int] = []
    try:
        import json as _json
        vid = getattr(cust, "vehicle_id", None)
        if isinstance(vid, list):
            veh_ids = [int(v) for v in vid if v]
        elif isinstance(vid, str):
            parsed = _json.loads(vid)
            if isinstance(parsed, list):
                veh_ids = [int(v) for v in parsed if v]
    except Exception:
        pass

    if veh_ids:
        q = (
            db.query(Vehicle)
            .filter(Vehicle.vehicle_id.in_(veh_ids))
            .order_by(Vehicle.vehicle_id)
            .all()
        )
        by_id = {v.vehicle_id: v for v in q}
        # preserve order from veh_ids
        for vid in veh_ids:
            v = by_id.get(vid)
            if not v:
                continue
            # collect per-vehicle photos from veh_photo_id / rc_photo_id (accept many shapes)
            photo_ids: List[int] = []
            photo_ids.extend(_ids_from_any(getattr(v, "veh_photo_id", None)))
            photo_ids.extend(_ids_from_any(getattr(v, "rc_photo_id", None)))
            v_photos = _presigned_list_for_doc_ids_ttl(db, photo_ids, ttl_seconds)

            vehicles_all.append({
                "vehicle_name": getattr(v, "vehicle_name", "") or "",
                "vehicle_model": getattr(v, "vehicle_model", "") or "",
                "registration_no": getattr(v, "registration_no", "") or "",
                "colour": getattr(v, "colour", "") or "",
                "photos": v_photos,   # list[str]
            })

    # (optional) fallback: if no per-vehicle photos at all, at least show the loan’s photos on the first card
    if vehicles_all and not any(v.get("photos") for v in vehicles_all) and loan_veh_photos:
        vehicles_all[0]["photos"] = loan_veh_photos

    # Use client-provided numbers (no recalculation)
    loan_meta = payload.loan_meta.model_dump()
    dues_summary = payload.dues_summary.model_dump()

    # Compute paid_rows if not provided, include due_number (1..N by ascending schedule_id)
    if payload.paid_rows is not None:
        paid_rows = [pr.model_dump() for pr in payload.paid_rows]
    else:
        sched_rows: List[LoanSchedule] = (
            db.query(LoanSchedule)
            .filter(LoanSchedule.loan_id == payload.loan_id)
            .order_by(LoanSchedule.schedule_id)  # ascending to build map
            .all()
        )
        seq_map = {s.schedule_id: i + 1 for i, s in enumerate(sched_rows)}  # 1..N
        today_ = date.today()
        paid = [
            s for s in sched_rows
            if (s.paid_date is not None) or (s.status and s.status != ScheduleStatus.pending)
        ]
        # newest first in UI, but due_number is from ascending map
        paid_rows = [{
            "due_number": seq_map.get(s.schedule_id),
            "date": (s.paid_date.isoformat() if s.paid_date else (s.due_date.isoformat() if s.due_date else "")),
            "pi_paid": _to_float(s.principal_paid) + _to_float(s.interest_paid),
            "penalty_paid": _to_float(s.penalty),
        } for s in sorted(paid, key=lambda x: (x.paid_date or x.due_date or today_), reverse=True)]

    # Render HTML
    html = _render_html(
        title=payload.title or "Seizing Card",
        client=client_block,
        guarantor=guarant_block,
        loan_meta=loan_meta,
        dues_summary=dues_summary,
        paid_rows=paid_rows,
        vehicle=None,                 # not used in multi-vehicle mode
        vehicle_photos=loan_veh_photos,
        vehicles_all=vehicles_all,    # NEW
    )

    # Upload short, readable key
    slug = _slug(cust.full_name or f"c{cust.customer_id}")
    code4 = uuid.uuid4().hex[:4]
    s3_key = f"seizing/{slug}/card-{datetime.now():%y%m%d}-{code4}.html"

    s3_client.put_object(
        Bucket=S3_BUCKET,
        Key=s3_key,
        Body=html.encode("utf-8"),
        ContentType="text/html; charset=utf-8",
        CacheControl="no-store",
    )

    share_url = _presign_get_ttl(s3_key, ttl_seconds)
    return {"status": 200, "share_url": share_url, "key": s3_key}
