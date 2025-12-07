"""
Attendance API routes for office users and owners
"""
from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks
from sqlalchemy.orm import Session
from sqlalchemy import func
from pydantic import BaseModel
from datetime import datetime, date, time, timedelta
from typing import Optional, List
from database import get_db
from models import Attendance, FinanceLocation, Finance, AuthUser, ExpoToken
from routes.notifications import send_expo_notifications
import calendar

router = APIRouter()

class PunchRequest(BaseModel):
    finance_id: int
    mobile: str
    user_role: Optional[str] = None
    latitude: float
    longitude: float
    action: str  # "punch_in" or "punch_out"

class AttendanceStatusRequest(BaseModel):
    finance_id: int
    mobile: str

class AttendanceResponse(BaseModel):
    success: bool
    message: str
    data: Optional[dict] = None

class DailyAttendanceRequest(BaseModel):
    finance_id: int
    date: str  # YYYY-MM-DD format

class AttendanceRecord(BaseModel):
    id: int
    mobile: str
    name: str
    date: str
    in_time: Optional[str]
    out_time: Optional[str]
    is_late: bool
    total_work_timing: Optional[str]

class DailyAttendanceResponse(BaseModel):
    success: bool
    message: str
    data: List[AttendanceRecord]

class MonthlyAttendanceRecord(BaseModel):
    name: str
    mobile: str
    present_days: int
    late_days: int
    total_days: int
    attendance_percentage: float

class MonthlyAttendanceResponse(BaseModel):
    success: bool
    message: str
    data: List[MonthlyAttendanceRecord]

def calculate_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate distance between two coordinates using Haversine formula"""
    import math

    R = 6371e3  # Earth's radius in meters
    φ1 = math.radians(lat1)
    φ2 = math.radians(lat2)
    Δφ = math.radians(lat2 - lat1)
    Δλ = math.radians(lon2 - lon1)

    a = (math.sin(Δφ / 2) * math.sin(Δφ / 2) +
         math.cos(φ1) * math.cos(φ2) *
         math.sin(Δλ / 2) * math.sin(Δλ / 2))
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return R * c  # Distance in meters

def is_late(punch_time: str, office_start_time: str) -> bool:
    """Check if punch in time is late compared to office start time"""
    try:
        punch_time_obj = datetime.strptime(punch_time, "%H:%M:%S").time()
        office_start_obj = datetime.strptime(office_start_time, "%H:%M").time()

        # Convert to minutes for easier comparison
        punch_minutes = punch_time_obj.hour * 60 + punch_time_obj.minute
        office_minutes = office_start_obj.hour * 60 + office_start_obj.minute

        # Consider late if more than 15 minutes after office start time
        return punch_minutes > (office_minutes + 15)
    except:
        return False

def calculate_work_duration(in_time: str, out_time: str) -> str:
    """Calculate total work duration between in and out time"""
    try:
        in_time_obj = datetime.strptime(in_time, "%H:%M:%S")
        out_time_obj = datetime.strptime(out_time, "%H:%M:%S")

        # Handle case where out_time is next day
        if out_time_obj < in_time_obj:
            out_time_obj += timedelta(days=1)

        duration = out_time_obj - in_time_obj
        total_seconds = int(duration.total_seconds())

        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60

        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    except:
        return "00:00:00"

def get_user_name_from_office_list(finance_id: int, mobile: str, db: Session) -> str:
    """Get user name from Finance table's office_name field based on mobile number"""
    try:
        finance_record = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance_record or not finance_record.office_name:
            return "Office User"

        # office_name is a list of dictionaries where key is name and value is mobile
        for office_entry in finance_record.office_name:
            for name, mobile_number in office_entry.items():
                if mobile_number == mobile:
                    return name

        return "Office User"
    except:
        return "Office User"

async def send_punch_notification_task(finance_id: int, employee_name: str, employee_mobile: str,
                                     action: str, punch_time: str, user_role: str):
    """
    Send notification to owner tokens when office user punches in/out
    """
    try:
        # 1. Check if user role is office
        if user_role != "office":
            print(f"❌ SKIPPING PUNCH NOTIFICATION: User role is {user_role}, not office")
            return {"status": "skipped", "reason": "Only office role triggers punch notifications"}

        # 2. Get finance details (finance_id, finance name) - need new DB session
        from database import get_db
        db = next(get_db())

        finance = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance:
            print(f"❌ Finance not found for ID: {finance_id}")
            return {"status": "error", "reason": "Finance not found"}

        finance_name = finance.name or f"Finance {finance_id}"

        # 3. Get owner phone numbers from finance table's owner_names field
        if not finance.owner_name:
            print(f"❌ No owner_names found in finance table for finance {finance_id}")
            return {"status": "no_owners", "reason": "No owner_names found in finance table"}

        # Extract phone numbers from owner_names structure [{name:phone}]
        owner_phones = []
        try:
            import json
            if isinstance(finance.owner_name, str):
                owner_data = json.loads(finance.owner_name)
            else:
                owner_data = finance.owner_name

            # Handle both list and dict formats
            if isinstance(owner_data, list):
                for owner_entry in owner_data:
                    if isinstance(owner_entry, dict):
                        for name, phone in owner_entry.items():
                            owner_phones.append(str(phone))
            elif isinstance(owner_data, dict):
                for name, phone in owner_data.items():
                    owner_phones.append(str(phone))

        except Exception as e:
            print(f"❌ Error parsing owner_names: {e}")
            return {"status": "error", "reason": f"Error parsing owner_names: {e}"}

        if not owner_phones:
            print(f"❌ No phone numbers extracted from owner_names")
            return {"status": "no_owners", "reason": "No phone numbers found in owner_names"}

        print(f"✅ Found {len(owner_phones)} owner phone numbers from finance table: {owner_phones}")

        # 4. Get all active and logged-in expo tokens for owners
        expo_tokens = db.query(ExpoToken).filter(
            ExpoToken.mobile_number.in_(owner_phones),
            ExpoToken.finance_id == finance_id,
            ExpoToken.role == "owner",
            ExpoToken.is_active == True,
            ExpoToken.is_logged_in == True
        ).all()

        if not expo_tokens:
            print(f"❌ No active logged-in expo tokens found for owners")
            return {"status": "no_tokens", "reason": "No active logged-in expo tokens found for owners"}

        print(f"✅ Found {len(expo_tokens)} active expo tokens for owners")

        # 5. Prepare notification content with finance name and employee info
        action_emoji = "🟢" if action == "punch_in" else "🔴"
        action_text = "Punched In" if action == "punch_in" else "Punched Out"

        title = f"{action_emoji} {action_text} - {finance_name}"

        body_parts = [
            f"▪️ Finance: {finance_name}",
            f"▪️ Employee: {employee_name}",
            f"▪️ Time: {punch_time}",
            f"▪️ Action: {action_text}"
        ]

        body = "\n".join(body_parts)

        # 6. Send notifications to all expo tokens
        expo_messages = []
        for token in expo_tokens:
            message = {
                "to": token.expo_token,
                "title": title,
                "body": body,
                "sound": "default",
                "priority": "high",
                "badge": 1,
                "data": {
                    "type": "attendance",
                    "finance_id": finance_id,
                    "employee_mobile": employee_mobile,
                    "employee_name": employee_name,
                    "action": action,
                    "punch_time": punch_time,
                    "date": date.today().isoformat()
                }
            }
            expo_messages.append(message)

        print(f"📱 Sending punch notifications to {len(expo_messages)} devices")

        # Send notifications using existing working function
        expo_results = await send_expo_notifications(expo_messages)

        success_count = sum(1 for result in expo_results if result.get("status") == "ok")

        print(f"✅ Punch notification sent successfully to {success_count}/{len(expo_messages)} tokens")

        return {
            "status": "sent",
            "message": f"Punch notifications sent to {success_count} owner devices",
            "details": {
                "finance_name": finance_name,
                "successful_sends": success_count,
                "total_tokens": len(expo_tokens),
                "employee_name": employee_name,
                "action": action_text,
                "punch_time": punch_time
            }
        }

    except Exception as e:
        print(f"❌ Error in send_punch_notification_task: {str(e)}")
        return {"status": "error", "message": str(e)}

@router.post("/punch", response_model=AttendanceResponse)
async def punch_attendance(
    request: PunchRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):
    """
    Handle punch in and punch out for office users
    """
    try:
        print(f"🔔 PUNCH REQUEST DEBUG:")
        print(f"   Action: {request.action}")
        print(f"   Mobile: {request.mobile}")
        print(f"   User Role: {request.user_role}")
        print(f"   Finance ID: {request.finance_id}")
        # Get office location for distance validation
        office_location = db.query(FinanceLocation).filter(
            FinanceLocation.finance_id == request.finance_id
        ).first()

        if not office_location:
            raise HTTPException(status_code=400, detail="Office location not configured")

        # Calculate distance from office
        distance = calculate_distance(
            request.latitude, request.longitude,
            float(office_location.latitude), float(office_location.longitude)
        )

        # Check if within 100m radius
        if distance > 100:
            return AttendanceResponse(
                success=False,
                message=f"You are {distance:.0f}m away from office. Please be within 100m to punch {request.action.split('_')[1]}.",
                data={"distance": distance}
            )

        current_date = date.today()
        current_time = datetime.now().strftime("%H:%M:%S")

        # Get user name from office_name field
        user_name = get_user_name_from_office_list(request.finance_id, request.mobile, db)

        # Get or create attendance record for today
        attendance_record = db.query(Attendance).filter(
            Attendance.finance_id == request.finance_id,
            Attendance.mobile == request.mobile,
            Attendance.date == current_date
        ).first()

        if request.action == "punch_in":
            if attendance_record and attendance_record.in_time:
                return AttendanceResponse(
                    success=False,
                    message="You have already punched in today",
                    data={"in_time": attendance_record.in_time}
                )

            # Check if late
            late_status = is_late(current_time, office_location.office_start_time)

            if attendance_record:
                # Update existing record
                attendance_record.in_time = current_time
                attendance_record.is_late = late_status
                attendance_record.name = user_name  # Update name from office_name field
                attendance_record.updated_at = datetime.now()
            else:
                # Create new record
                attendance_record = Attendance(
                    finance_id=request.finance_id,
                    mobile=request.mobile,
                    name=user_name,
                    date=current_date,
                    in_time=current_time,
                    is_late=late_status
                )
                db.add(attendance_record)

            db.commit()
            db.refresh(attendance_record)

            # 🔔 Send punch in notification to owners
            try:
                print(f"🔔 Attempting to send punch in notification...")
                print(f"   User Role: {request.user_role}")
                print(f"   Employee: {user_name}")
                print(f"   Finance ID: {request.finance_id}")

                # Send notification using background task
                background_tasks.add_task(
                    send_punch_notification_task,
                    finance_id=request.finance_id,
                    employee_name=user_name,
                    employee_mobile=request.mobile,
                    action="punch_in",
                    punch_time=current_time,
                    user_role=request.user_role or "unknown"
                )

                print(f"✅ Punch in notification task added to background queue")

            except Exception as e:
                # Don't block attendance on notification failures
                print(f"⚠️ Punch notification error (non-blocking): {str(e)}")
                pass

            return AttendanceResponse(
                success=True,
                message=f"Punched in successfully at {current_time}",
                data={
                    "in_time": current_time,
                    "is_late": late_status,
                    "distance": distance
                }
            )

        elif request.action == "punch_out":
            if not attendance_record or not attendance_record.in_time:
                return AttendanceResponse(
                    success=False,
                    message="You need to punch in first",
                    data=None
                )

            if attendance_record.out_time:
                return AttendanceResponse(
                    success=False,
                    message="You have already punched out today",
                    data={"out_time": attendance_record.out_time}
                )

            # Calculate work duration
            work_duration = calculate_work_duration(attendance_record.in_time, current_time)

            # Update record with punch out
            attendance_record.out_time = current_time
            attendance_record.total_work_timing = work_duration
            attendance_record.updated_at = datetime.now()

            db.commit()
            db.refresh(attendance_record)

            # 🔔 Send punch out notification to owners
            try:
                print(f"🔔 Attempting to send punch out notification...")
                print(f"   User Role: {request.user_role}")
                print(f"   Employee: {attendance_record.name}")
                print(f"   Finance ID: {request.finance_id}")

                # Send notification using background task
                background_tasks.add_task(
                    send_punch_notification_task,
                    finance_id=request.finance_id,
                    employee_name=attendance_record.name,
                    employee_mobile=request.mobile,
                    action="punch_out",
                    punch_time=current_time,
                    user_role=request.user_role or "unknown"
                )

                print(f"✅ Punch out notification task added to background queue")

            except Exception as e:
                # Don't block attendance on notification failures
                print(f"⚠️ Punch notification error (non-blocking): {str(e)}")
                pass

            return AttendanceResponse(
                success=True,
                message=f"Punched out successfully. Work duration: {work_duration}",
                data={
                    "out_time": current_time,
                    "work_duration": work_duration,
                    "distance": distance
                }
            )

    except Exception as e:
        print("errror",e)
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error processing attendance: {str(e)}")

@router.get("/status", response_model=AttendanceResponse)
async def get_attendance_status(
    finance_id: int,
    mobile: str,
    db: Session = Depends(get_db)
):
    """
    Get current attendance status for office user on home page
    """
    try:
        current_date = date.today()

        attendance_record = db.query(Attendance).filter(
            Attendance.finance_id == finance_id,
            Attendance.mobile == mobile,
            Attendance.date == current_date
        ).first()

        if not attendance_record:
            return AttendanceResponse(
                success=True,
                message="No attendance record for today",
                data={
                    "is_punched_in": False,
                    "in_time": None,
                    "out_time": None,
                    "is_late": False,
                    "work_duration": None
                }
            )

        # Calculate current work duration if punched in but not out
        work_duration = None
        if attendance_record.in_time:
            if attendance_record.out_time:
                work_duration = attendance_record.total_work_timing
            else:
                # Calculate current work duration
                current_time = datetime.now().strftime("%H:%M:%S")
                work_duration = calculate_work_duration(attendance_record.in_time, current_time)

        return AttendanceResponse(
            success=True,
            message="Attendance status retrieved successfully",
            data={
                "is_punched_in": bool(attendance_record.in_time and not attendance_record.out_time),
                "in_time": attendance_record.in_time,
                "out_time": attendance_record.out_time,
                "is_late": attendance_record.is_late,
                "work_duration": work_duration
            }
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error retrieving attendance status: {str(e)}")

@router.get("/daily", response_model=DailyAttendanceResponse)
async def get_daily_attendance(
    finance_id: int,
    date: str = None,
    db: Session = Depends(get_db)
):
    """
    Get daily attendance for all employees for owners to view
    Date format: YYYY-MM-DD (optional, defaults to today)
    """
    try:
        # Use today's date if no date provided
        if date:
            attendance_date = datetime.strptime(date, "%Y-%m-%d").date()
        else:
            attendance_date = datetime.now().date()

        attendance_records = db.query(Attendance).filter(
            Attendance.finance_id == finance_id,
            Attendance.date == attendance_date
        ).order_by(Attendance.name).all()

        records = []
        for record in attendance_records:
            records.append(AttendanceRecord(
                id=record.id,
                mobile=record.mobile,
                name=record.name,
                date=record.date.isoformat(),
                in_time=record.in_time,
                out_time=record.out_time,
                is_late=record.is_late,
                total_work_timing=record.total_work_timing
            ))

        return DailyAttendanceResponse(
            success=True,
            message="Daily attendance retrieved successfully",
            data=records
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error retrieving daily attendance: {str(e)}")

@router.get("/monthly", response_model=MonthlyAttendanceResponse)
async def get_monthly_attendance(
    finance_id: int,
    month: int,
    year: int,
    db: Session = Depends(get_db)
):
    """
    Get monthly attendance statistics for all office members
    Shows all office members even if they have zero attendance
    """
    try:
        # Get finance record to access office_name
        finance_record = db.query(Finance).filter(Finance.finance_id == finance_id).first()
        if not finance_record or not finance_record.office_name:
            return MonthlyAttendanceResponse(
                success=False,
                message="Office members not configured",
                data=[]
            )

        # Calculate total working days in the month
        total_days = calendar.monthrange(year, month)[1]

        # Create start and end dates for the month
        start_date = date(year, month, 1)
        end_date = date(year, month, total_days)

        # Get all office members from office_name field
        office_members = []
        for office_entry in finance_record.office_name:
            for name, mobile_number in office_entry.items():
                office_members.append({
                    "name": name,
                    "mobile": mobile_number
                })

        monthly_records = []

        for member in office_members:
            # Get attendance records for this member in the specified month
            attendance_records = db.query(Attendance).filter(
                Attendance.finance_id == finance_id,
                Attendance.mobile == member["mobile"],
                Attendance.date >= start_date,
                Attendance.date <= end_date
            ).all()

            # Calculate statistics
            present_days = 0
            late_days = 0

            for record in attendance_records:
                if record.in_time:  # Consider present if they punched in
                    present_days += 1
                    if record.is_late:
                        late_days += 1

            # Calculate attendance percentage
            attendance_percentage = (present_days / total_days) * 100 if total_days > 0 else 0

            monthly_records.append(MonthlyAttendanceRecord(
                name=member["name"],
                mobile=member["mobile"],
                present_days=present_days,
                late_days=late_days,
                total_days=total_days,
                attendance_percentage=round(attendance_percentage, 1)
            ))

        # Sort by name for consistent display
        monthly_records.sort(key=lambda x: x.name)

        return MonthlyAttendanceResponse(
            success=True,
            message="Monthly attendance retrieved successfully",
            data=monthly_records
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error retrieving monthly attendance: {str(e)}")