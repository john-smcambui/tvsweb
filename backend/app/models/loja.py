"""Lojas: a mesma lista oficial do DVRweb (app.models.dvr.LojaCodigo)."""
import enum


class LojaCodigo(str, enum.Enum):
    """Código da loja/unidade onde o DVR está instalado (lista oficial da
    empresa). Códigos "005" (Loja Norte, antigo) e "003" nunca existiram
    aqui como unidade final — a numeração oficial pula de 002 pra 004 e
    segue 006/007/008; ver migração de re-numeração em `app/db/migrate.py`
    para bases que ainda tenham DVRs com os códigos 005/006/007 antigos."""

    MATRIZ = "001"
    LOJA_PRAIA = "002"
    LOJA_CENTRO = "004"
    LOJA_NORTE = "006"
    LOJA_SUL = "007"
    LOJA_LESTE = "008"
    DEPARTAMENTO_PESSOAL = "DP/RH"
    MONITORAMENTO = "MON"
