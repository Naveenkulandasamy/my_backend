"""
Seed script to populate vehicle_name_master table with common vehicle names.
Run: python seed_vehicle_names.py
"""
from database import SessionLocal
from models import VehicleNameMaster, Base
from sqlalchemy import select

# Common vehicle names categorized by type
VEHICLE_DATA = {
    "bike": [
        "Splendor", "HF Deluxe", "Passion", "Glamour", "Super Splendor", "Xtreme", "Achiever",
        "Shine", "SP125", "Unicorn", "Dream Yuga", "Dream Neo",
        "Pulsar 125", "Pulsar 150", "Pulsar 180", "Pulsar 220F", "Platina 100", "Platina 110", "Discover", "CT100", "CT110",
        "Star City", "Star City Plus", "TVS Sport", "Radeon",
        "FZ", "FZ S", "FZ FI", "R15", "MT 15", "FZ25",
        "Pulsar NS160", "Pulsar NS200", "Pulsar RS200", "Dominar 250", "Dominar 400",
        "Apache RTR 160", "Apache RTR 180", "Apache RTR 200", "Apache RR310",
        "Duke 125", "Duke 200", "Duke 250", "Duke 390", "RC 125", "RC 200", "RC 390",
        "Bullet 350", "Classic 350", "Classic 500", "Thunderbird", "Meteor 350", "Hunter 350", "Himalayan",
        "Gixxer", "Gixxer SF", "Hornet 160R", "XBlade"
    ],
    "scooter": [
        "Activa", "Activa 125", "Dio",
        "Jupiter", "Ntorq 125", "Wego", "Scooty Pep Plus", "Scooty Zest",
        "Access 125", "Burgman Street",
        "Maestro", "Maestro Edge", "Pleasure", "Pleasure Plus", "Destini 125", "Duet", "Xoom",
        "Ray", "Ray ZR", "Fascino"
    ],
    "electric": [
        "Ola S1", "Ola S1 Pro",
        "Ather 450", "Ather 450X",
        "iQube Electric",
        "Chetak Electric",
        "Vida V1",
        "Nexon EV", "Tigor EV", "Tiago EV",
        "ZS EV", "Kona Electric"
    ],
    "car": [
        # Hatchbacks
        "Alto", "Alto 800", "Alto K10", "WagonR", "Swift", "Celerio", "Baleno", "Ritz", "Ignis",
        "Santro", "i10", "Grand i10", "i20", "Elite i20", "i20 N Line",
        "Indica", "Indica Vista", "Tiago", "Altroz",
        "Kwid", "Micra",
        # Sedans
        "Dzire", "Ciaz", "City", "Amaze", "Verna", "Xcent", "Aura", "Tigor", "Zest", "Rapid", "Slavia", "Vento", "Virtus",
        # SUVs/Crossovers
        "Creta", "Venue", "Seltos", "Sonet", "Brezza", "Vitara Brezza", "S Cross", "Fronx", "Grand Vitara",
        "Nexon", "Punch", "XUV300", "XUV500", "XUV700", "Scorpio", "Scorpio N", "Thar",
        "Duster", "Kiger", "Magnite", "EcoSport",
        # MPVs
        "Innova", "Innova Crysta", "Fortuner", "Ertiga", "XL6", "Eeco", "Carens", "Bolero", "Marazzo", "Triber"
    ]
}


def seed_vehicle_names():
    """Insert all common vehicle names into the database."""
    db = SessionLocal()
    try:
        inserted = 0
        skipped = 0

        for vehicle_type, names in VEHICLE_DATA.items():
            for name in names:
                # Check if already exists (common name with finance_id=NULL)
                existing = db.execute(
                    select(VehicleNameMaster).where(
                        VehicleNameMaster.name == name,
                        VehicleNameMaster.finance_id == None
                    )
                ).scalar_one_or_none()

                if existing:
                    skipped += 1
                    continue

                # Insert new common name
                new_name = VehicleNameMaster(
                    name=name,
                    vehicle_type=vehicle_type,
                    finance_id=None  # NULL = common/global name
                )
                db.add(new_name)
                inserted += 1

        db.commit()
        print(f"Seed completed: {inserted} inserted, {skipped} skipped (already exist)")

        # Print counts by type
        for vehicle_type in VEHICLE_DATA.keys():
            count = db.execute(
                select(VehicleNameMaster).where(
                    VehicleNameMaster.vehicle_type == vehicle_type,
                    VehicleNameMaster.finance_id == None
                )
            ).scalars().all()
            print(f"  {vehicle_type}: {len(count)} names")

    except Exception as e:
        db.rollback()
        print(f"Error seeding vehicle names: {e}")
        raise
    finally:
        db.close()


if __name__ == "__main__":
    seed_vehicle_names()
