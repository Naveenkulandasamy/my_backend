import os
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker


ENVIRONMENT = "production"

if ENVIRONMENT == "production":
    DATABASE_URL = "mysql+pymysql://admin:StrongAdmin123!@finverify-db.c1cqgesqqb8k.ap-south-2.rds.amazonaws.com:3306/finverifydb"
else:
    DATABASE_URL = "mysql+pymysql://root@localhost:3306/latestdb"

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        
        db.close()




