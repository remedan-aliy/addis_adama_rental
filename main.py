"""Addis–Adama Rental: minimal backend API (stage 1).
Secrets come from environment variables, never from this file."""
import os
import secrets
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
ADMIN_API_KEY = os.environ["ADMIN_API_KEY"]
ORIGINS = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",")]

db = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)
app = FastAPI(title="Addis–Adama Rental API")
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS,
                   allow_methods=["*"], allow_headers=["*"])

PHONE = r"^[0-9+ ]{9,15}$"


def require_admin(x_admin_key: str = Header(default="")):
    if not secrets.compare_digest(x_admin_key, ADMIN_API_KEY):
        raise HTTPException(401, "Admin access only")


def get_or_create_user(name: str, phone: str, role: str) -> str:
    found = db.table("users").select("id").eq("phone", phone).limit(1).execute().data
    if found:
        return found[0]["id"]
    row = db.table("users").insert(
        {"full_name": name, "phone": phone, "role": role}).execute().data[0]
    return row["id"]


# ---------- Models ----------
class PropertyIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    phone: str = Field(pattern=PHONE)
    posted_as: Literal["owner", "agent"] = "owner"
    title: str = Field(min_length=5, max_length=80)
    city: Literal["Addis Ababa", "Adama"]
    neighborhood: str = Field(min_length=2, max_length=80)
    property_type: Literal["apartment", "house", "condominium", "studio", "room"]
    monthly_rent_etb: int = Field(gt=0, le=10_000_000)
    bedrooms: int = Field(ge=0, le=20)
    bathrooms: int = Field(ge=0, le=20)
    description: str = Field(min_length=10, max_length=2000)


class InquiryIn(BaseModel):
    property_id: str
    full_name: str = Field(min_length=2, max_length=100)
    phone: str = Field(pattern=PHONE)
    message: str = Field(min_length=1, max_length=1000)


class Decision(BaseModel):
    decision: Literal["approved", "rejected"]


class InquiryDecision(BaseModel):
    decision: Literal["approved", "declined"]


class Availability(BaseModel):
    availability_status: Literal["available", "rented"]


# ---------- Public endpoints ----------
@app.get("/health")
def health():
    return {"ok": True}


@app.get("/properties")
def list_properties(city: Optional[Literal["Addis Ababa", "Adama"]] = None,
                    neighborhood: Optional[str] = Query(None, max_length=80),
                    max_price: Optional[int] = Query(None, gt=0),
                    min_bedrooms: Optional[int] = Query(None, ge=0, le=20)):
    q = db.table("public_properties").select("*")
    if city:
        q = q.eq("city", city)
    if neighborhood:
        q = q.ilike("neighborhood", f"%{neighborhood}%")
    if max_price:
        q = q.lte("monthly_rent_etb", max_price)
    if min_bedrooms:
        q = q.gte("bedrooms", min_bedrooms)
    return q.order("created_at", desc=True).limit(50).execute().data


@app.get("/properties/{property_id}")
def get_property(property_id: str):
    rows = db.table("public_properties").select("*").eq("id", property_id).execute().data
    if not rows:
        raise HTTPException(404, "Property not found")
    return rows[0]


@app.post("/properties", status_code=201)
def post_property(p: PropertyIn):
    role = "landlord" if p.posted_as == "owner" else "agent"
    owner_id = get_or_create_user(p.full_name, p.phone, role)
    row = db.table("properties").insert({
        "owner_user_id": owner_id, "posted_as": p.posted_as, "title": p.title,
        "city": p.city, "neighborhood": p.neighborhood,
        "property_type": p.property_type, "monthly_rent_etb": p.monthly_rent_etb,
        "bedrooms": p.bedrooms, "bathrooms": p.bathrooms,
        "description": p.description}).execute().data[0]
    return {"id": row["id"], "moderation_status": "pending"}


@app.post("/inquiries", status_code=201)
def send_inquiry(i: InquiryIn):
    ok = (db.table("public_properties").select("id").eq("id", i.property_id)
          .execute().data)
    if not ok:
        raise HTTPException(404, "Property is not available")
    renter_id = get_or_create_user(i.full_name, i.phone, "renter")
    row = db.table("inquiries").insert({
        "property_id": i.property_id, "renter_user_id": renter_id,
        "message": i.message}).execute().data[0]
    return {"reference_code": row["reference_code"], "status": "pending"}


@app.get("/inquiries/{code}")
def inquiry_status(code: str):
    rows = db.table("inquiries").select("status, property_id").eq(
        "reference_code", code.upper()).execute().data
    if not rows:
        raise HTTPException(404, "Reference code not found")
    inq = rows[0]
    out = {"status": inq["status"]}
    if inq["status"] == "approved":  # contact is released only after admin approval
        prop = db.table("properties").select("title, owner_user_id, posted_as").eq(
            "id", inq["property_id"]).execute().data[0]
        owner = db.table("users").select("full_name, phone").eq(
            "id", prop["owner_user_id"]).execute().data[0]
        out["property"] = prop["title"]
        out["contact"] = {"name": owner["full_name"], "phone": owner["phone"],
                          "role": prop["posted_as"]}
    return out


# ---------- Admin endpoints (send header X-Admin-Key) ----------
@app.get("/admin/properties/pending", dependencies=[Depends(require_admin)])
def pending_properties():
    return db.table("properties").select("*").eq(
        "moderation_status", "pending").order("created_at").execute().data


@app.post("/admin/properties/{property_id}/review", dependencies=[Depends(require_admin)])
def review_property(property_id: str, d: Decision):
    db.table("properties").update({
        "moderation_status": d.decision,
        "reviewed_at": datetime.now(timezone.utc).isoformat()}).eq(
        "id", property_id).execute()
    return {"id": property_id, "moderation_status": d.decision}


@app.post("/admin/properties/{property_id}/availability", dependencies=[Depends(require_admin)])
def set_availability(property_id: str, a: Availability):
    db.table("properties").update(
        {"availability_status": a.availability_status}).eq("id", property_id).execute()
    return {"id": property_id, "availability_status": a.availability_status}


@app.get("/admin/inquiries", dependencies=[Depends(require_admin)])
def pending_inquiries():
    out = []
    rows = db.table("inquiries").select("*").eq("status", "pending").order(
        "created_at").execute().data
    for r in rows:
        prop = db.table("properties").select("title, owner_user_id").eq(
            "id", r["property_id"]).execute().data[0]
        owner = db.table("users").select("full_name, phone").eq(
            "id", prop["owner_user_id"]).execute().data[0]
        renter = db.table("users").select("full_name, phone").eq(
            "id", r["renter_user_id"]).execute().data[0]
        out.append({"reference_code": r["reference_code"], "property": prop["title"],
                    "message": r["message"], "renter": renter, "owner": owner})
    return out


@app.post("/admin/inquiries/{code}/review", dependencies=[Depends(require_admin)])
def review_inquiry(code: str, d: InquiryDecision):
    db.table("inquiries").update({
        "status": d.decision,
        "reviewed_at": datetime.now(timezone.utc).isoformat()}).eq(
        "reference_code", code.upper()).execute()
    return {"reference_code": code.upper(), "status": d.decision}
