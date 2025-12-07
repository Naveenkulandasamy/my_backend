from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from fastapi import HTTPException
from jose import jwt, JWTError
from utils.security import SECRET_KEY, ALGORITHM



import logging

logger = logging.getLogger("auth_middleware")
logger.setLevel(logging.DEBUG)



class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        print("Middleware triggered", flush=True)
        if request.scope["type"] == "websocket":
            return await call_next(request)

        if request.url.path.startswith("/websocket_feed/ws"):
            return await call_next(request)


        
        public_paths = [
            "/auth/request_otp","/auth/verify_otp","/auth/verify","/auth/select_role",]

        if any(request.url.path.startswith(path) for path in public_paths):
            return await call_next(request)
        
   
        auth_header = request.headers.get("Authorization")
      

        if not auth_header:
            raise HTTPException(status_code=401, detail="Missing Authorization header")
        
        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise HTTPException(status_code=401, detail="Invalid authorization header format")
        
        token = parts[1]
        
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            request.state.user = payload.get("sub")
        

        except jwt.ExpiredSignatureError:
            return JSONResponse(status_code=401, content={"detail": "Session expired, Please Login again"})
        except JWTError:
            raise HTTPException(status_code=401, detail="Invalid token")
        
      
        return await call_next(request)
