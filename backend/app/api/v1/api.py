from fastapi import APIRouter

from app.api.v1 import app_kiosk, app_tv, dvrs, eu, mediaweb, quiosques, tvs

api_router = APIRouter()
api_router.include_router(tvs.router)
api_router.include_router(dvrs.router)
api_router.include_router(eu.router)
api_router.include_router(mediaweb.router)
api_router.include_router(quiosques.router)
api_router.include_router(app_kiosk.router)  # agente do quiosque: /api/v1/kiosk
# app da TV: caminho novo (/api/v1/app) e o antigo do DVRweb (/api/v1/tv), mesmas rotas
api_router.include_router(app_tv.router, prefix="/app")
api_router.include_router(app_tv.router, prefix=app_tv.LEGACY_PREFIX, include_in_schema=False)
