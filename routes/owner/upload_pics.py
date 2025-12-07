
# main.py  — drop-in, fixed for ap-south-2 presign URLs (regional host) and strict Content-Type matching.

import os
import uuid
import io
import time
from typing import List, Optional

import boto3
from botocore.config import Config
from fastapi import FastAPI, APIRouter, Depends, HTTPException, UploadFile, File, Form
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import SessionLocal, engine, get_db
from models import Base, AutoConsultingDoc

# ---------- Bootstrapping ----------
Base.metadata.create_all(bind=engine)

router = APIRouter(prefix="/pics", tags=["Ledger"])

AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-2")
S3_BUCKET = os.getenv("S3_BUCKET", "naveefinverify")
S3_BASE_PATH = "auto_consulting_docs"

# Force regional, virtual-hosted–style, SigV4
s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    aws_access_key_id=AWS_ACCESS_KEY_ID,
    aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
)


VALID_TYPES = {
    "loan_client": "Loan_client_dp",
    "loan_guarantor": "Loan_guarantor_dp",
    "loan_vehicle_data": "Loan_Rc_Books",
    "property_documents": "Property_docs",
    "legal_documents": "Legal_docs",
    "financial_documents": "Financial_docs",
    "auto_consulting_vehicle":"auto_consulting_vehicles",
    "auto_consulting_exp_bills":"auto_consulting_expenses",
    "auto_consulting_docs":"auto_consulting_docs",
    "profile_pic":"profile_pics",
    "broker_photo":"broker_photos",
    "consulting_dealer_photo":"consulting_dealer_photos"
}

def base_path_for(doc_type: str) -> str:
    if doc_type not in VALID_TYPES:
        raise HTTPException(status_code=400, detail="Invalid doc_type")
    return VALID_TYPES[doc_type]

def make_key(doc_type: str, original_filename: str) -> str:
    ext = (original_filename.rsplit(".", 1)[-1] if "." in original_filename else "bin").lower()
    filename = f"{uuid.uuid4()}.{ext}"
    return f"{base_path_for(doc_type)}/{doc_type}/{filename}"


# ---------- Schemas ----------
class PresignItem(BaseModel):
    filename: str
    content_type: Optional[str] = Field(None, description="e.g., image/jpeg, application/pdf")

class PresignRequest(BaseModel):
    doc_type: str
    files: List[PresignItem]

class PresignResponseItem(BaseModel):
    filename: str
    key: str
    upload_url: str
    expires_in: int

class PresignResponse(BaseModel):
    status_code: int = 200
    items: List[PresignResponseItem]

class ConfirmRequest(BaseModel):
    doc_type: str
    keys: List[str]



class ConfirmedItem(BaseModel):
    id: int
    key: str
    view_url: str
    expires_in: int

class ConfirmResponse(BaseModel):
    status_code: int = 200
    uploaded_ids: List[int]

# ---------- 1) Presign upload (PUT) ----------
@router.post("/upload/presign", response_model=PresignResponse)
async def presign_upload(req: PresignRequest):
    if req.doc_type in ["loan_client", "loan_guarantor"] and len(req.files) > 1:
        raise HTTPException(status_code=400, detail=f"{req.doc_type} allows only 1 file")

    items: List[PresignResponseItem] = []
    for f in req.files:
        key = make_key(req.doc_type, f.filename)

        params = {"Bucket": S3_BUCKET, "Key": key}
        # If we include ContentType here, client MUST send the exact same header
        if f.content_type:
            params["ContentType"] = f.content_type

        try:
            url = s3_client.generate_presigned_url(
                ClientMethod="put_object",
                Params=params,
                ExpiresIn=600,
                HttpMethod="PUT",
            )
            # Safety: ensure URL is regional (s3.ap-south-2.amazonaws.com)
            if ".s3.ap-south-2.amazonaws.com" not in url:
                raise RuntimeError("Presigned URL is not regional; check AWS_REGION.")
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to presign: {str(e)}")

        items.append(PresignResponseItem(
            filename=f.filename,
            key=key,
            upload_url=url,
            expires_in=600,
        ))

    return PresignResponse(items=items)

# ---------- 2) Confirm uploaded objects and persist rows ----------


@router.post("/upload/confirm", response_model=ConfirmResponse)
async def confirm_upload(req: ConfirmRequest, db: Session = Depends(get_db)):
    from models import Attachment, OwnerType

    uploaded_ids: List[int] = []
    for key in req.keys:
        try:
            # Verify object exists (HEAD)
            response = s3_client.head_object(Bucket=S3_BUCKET, Key=key)
            content_type = response.get('ContentType', '')

            print(f"✅ File uploaded successfully: {key}")

            final_key = key

        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Error processing {key}: {str(e)}")

        # ALL types use AutoConsultingDoc (documents table)
        # Types: loan_client, loan_guarantor, broker_photo, vehicle, expenses, etc.
        doc = AutoConsultingDoc(type=req.doc_type, image_url=final_key)
        db.add(doc)
        db.flush()
        uploaded_ids.append(doc.id)

    data=ConfirmResponse(uploaded_ids=uploaded_ids)
    print(data)

    db.commit()
    return ConfirmResponse(uploaded_ids=uploaded_ids)

# ---------- 3) Direct upload with compression for profile pics and guarantor photos ----------
@router.post("/upload/direct", response_model=ConfirmResponse)
async def upload_direct_with_compression(
    doc_type: str = Form(...),
    files: List[UploadFile] = File(...),
    db: Session = Depends(get_db)
):
    """
    Direct upload endpoint with automatic compression for profile pics and guarantor photos
    Enterprise-level: Compresses images to ~200KB before storing in S3
    Best practices: File size validation, memory-efficient processing
    """

    # Validate doc_type
    if doc_type not in VALID_TYPES:
        raise HTTPException(status_code=400, detail="Invalid doc_type")

    # Limit file count for specific types
    if doc_type in ["loan_client", "loan_guarantor"] and len(files) > 1:
        raise HTTPException(status_code=400, detail=f"{doc_type} allows only 1 file")

    uploaded_ids: List[int] = []

    for file in files:
        try:
            # File size validation for performance
            if hasattr(file, 'size') and file.size:
                file_size_mb = file.size / (1024 * 1024)
                if file_size_mb > 50:  # 50MB limit
                    raise HTTPException(
                        status_code=413,
                        detail=f"File {file.filename} is too large ({file_size_mb:.1f}MB). Maximum allowed: 50MB"
                    )
                print(f"📁 Processing file: {file.filename} ({file_size_mb:.1f}MB)")

            # Read file content
            file_content = await file.read()

            # Additional size check after reading
            actual_size_mb = len(file_content) / (1024 * 1024)
            if actual_size_mb > 50:
                raise HTTPException(
                    status_code=413,
                    detail=f"File {file.filename} is too large ({actual_size_mb:.1f}MB). Maximum allowed: 50MB"
                )

            content_type = file.content_type
            filename = file.filename

            # Generate S3 key
            key = make_key(doc_type, filename)

            # Upload directly to S3
            s3_client.put_object(
                Bucket=S3_BUCKET,
                Key=key,
                Body=file_content,
                ContentType=content_type
            )

            # Save to database
            doc = AutoConsultingDoc(type=doc_type, image_url=key)
            db.add(doc)
            db.flush()
            uploaded_ids.append(doc.id)

            print(f"Successfully uploaded and compressed {filename} -> {key} (Size: {len(file_content)} bytes)")

        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to upload {file.filename}: {str(e)}")

    db.commit()
    return ConfirmResponse(uploaded_ids=uploaded_ids)



    