import os
import re
import json
import time
import random
import urllib.request
import urllib.error
from datetime import datetime, timezone
from collections import OrderedDict

# --------------------------------------------------------------------------
# Tenta usar curl_cffi (imita a "impressão digital" TLS de um browser real).
# Ajuda o Investidor10 e o Fundamentus a não caírem em bloqueio anti-bot
# vindo de IP de datacenter (GitHub Actions). Se não estiver instalado, cai
# pro urllib puro.
# --------------------------------------------------------------------------
try:
    from curl_cffi import requests as cffi_requests
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False

try:
    from bs4 import BeautifulSoup
    HAS_BS4 = True
except ImportError:
    HAS_BS4 = False

BRAPI_TOKEN = os.environ.get("BRAPI_TOKEN", "").strip()
ENABLE_INVESTIDOR10 = os.environ.get("ENABLE_INVESTIDOR10", "true").strip().lower() != "false"
ENABLE_YAHOO = os.environ.get("ENABLE_YAHOO", "true").strip().lower() != "false"
ENABLE_BRAPI = os.environ.get("ENABLE_BRAPI", "true").strip().lower() != "false"

TICKERS_FILE = "tickers.txt"
OUTPUT_FILE = "fiis.json"
SCRAPE_TIMEOUT = 15
SCRAPE_SLEEP_MIN = float(os.environ.get("SCRAPE_SLEEP_MIN", "0.45"))
SCRAPE_SLEEP_MAX = float(os.environ.get("SCRAPE_SLEEP_MAX", "0.95"))
YAHOO_SLEEP_MIN = float(os.environ.get("YAHOO_SLEEP_MIN", "0.15"))
YAHOO_SLEEP_MAX = float(os.environ.get("YAHOO_SLEEP_MAX", "0.35"))
MAX_CONSECUTIVE_BLOCKS = int(os.environ.get("MAX_CONSECUTIVE_BLOCKS", "5"))

# --------------------------------------------------------------------------
# Janela de checagem do Investidor10:
# Fornece nome completo, segmento real (incluindo "Fiagros"), VPA, CNPJ e
# histórico de proventos mês a mês. Só raspamos um ticker quando:
#   (a) nunca tivemos dado dele (ex: Fiagros recém-adicionados);
#   (b) já faz tempo demais que não checamos (rede de segurança);
#   (c) hoje cai dentro da janela em volta do dia em que anuncia provento; ou
#   (d) é um Fiagro que ainda não possui CNPJ ou DY/proventos semeados.
# --------------------------------------------------------------------------
JANELA_DIAS_PROVENTO = int(os.environ.get("JANELA_DIAS_PROVENTO", "5"))
CHECAGEM_SEGURANCA_DIAS = int(os.environ.get("CHECAGEM_SEGURANCA_DIAS", "10"))

# --------------------------------------------------------------------------
# Proteção rígida da cota da brapi (Plano Gratuito atual: 1.000 req/mês):
# Com Fundamentus + Investidor10 + Yahoo Finance (.SA) rodando ANTES, a
# brapi vira 4º nível de emergência. Teto diário de 15 tickers + cooldown de
# 14 dias em falhas/404 garante consumo bem abaixo do limite mensal.
# --------------------------------------------------------------------------
LIMIAR_FALHA_AMPLA_PCT = float(os.environ.get("LIMIAR_FALHA_AMPLA_PCT", "0.5"))
BRAPI_FALLBACK_MAX_TICKERS = int(os.environ.get("BRAPI_FALLBACK_MAX_TICKERS", "15"))
BRAPI_MISS_COOLDOWN_DAYS = int(os.environ.get("BRAPI_MISS_COOLDOWN_DAYS", "14"))
YAHOO_MISS_COOLDOWN_DAYS = int(os.environ.get("YAHOO_MISS_COOLDOWN_DAYS", "7"))

# --------------------------------------------------------------------------
# Identificadores internos de fonte gravados no fiis.json
# --------------------------------------------------------------------------
FONTE_FUNDAMENTUS = "f4"
FONTE_INVESTIDOR10 = "i7"
FONTE_YAHOO = "y5"
FONTE_BRAPI = "b2"

# --------------------------------------------------------------------------
# Catálogo verificado de Fiagros ativos na B3 + Units de ações terminadas em 11.
# Novos Fiagros adicionados futuramente no tickers.txt também são detectados
# automaticamente quando o Investidor10 retornar segmento "Fiagros".
# --------------------------------------------------------------------------
KNOWN_FIAGROS = {
    "AAGR11", "AAZQ11", "AGRX11", "BBGO11", "BRFT11", "BTAG11", "BTRA11",
    "CPTR11", "CRAA11", "DCRA11", "EGAF11", "FGAA11", "FLEM11", "FTCA11",
    "FZDA11", "FZDB11", "GCRA11", "GRWA11", "HGAG11", "IAAG11", "IAGR11",
    "JGPX11", "KNCA11", "KOPA11", "LAFI11", "LSAG11", "NEXG11", "OIAG11",
    "PLCA11", "ROCA11", "RURA11", "RZAG11", "RZEO11", "SNAG11", "SNFZ11",
    "VCRA11", "VGIA11", "VHFA11", "VICA11", "XPCA11",
}

STOCK_UNITS = {
    "TAEE11", "SANB11", "KLBN11", "BPAC11", "SAPR11", "ALUP11", "ENGI11",
    "TRPL11", "CPLE11", "SULA11", "ELET11", "AESB11", "RPMG11", "PPLA11",
    "GETT11", "BRBI11", "BRGE11", "MODL11", "RNEW11", "TIET11", "BIDI11",
    "IGTI11", "BFRE11", "PTCA11",
}

# Cabeçalhos mínimos para curl_cffi: preserva User-Agent e Sec-CH-UA nativos
# do perfil TLS impersonado (zero divergência TLS vs UA).
CFFI_HTML_HEADERS = {
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
}

CFFI_JSON_HEADERS = {
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "application/json,text/plain,*/*",
}

# Fallback completo para urllib quando curl_cffi não estiver instalado.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
}

SOFT_BLOCK_MARKERS = (
    "<title>just a moment...</title>",
    "attention required! | cloudflare",
    "cf-browser-verification",
    "challenge-platform",
    "enable javascript and cookies to continue",
    "access denied",
    "too many requests",
)


class BlockedError(Exception):
    """Sinaliza bloqueio temporário / rate-limit (403/429/503 ou página de desafio WAF)."""
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def _new_session():
    if HAS_CURL_CFFI:
        return cffi_requests.Session(impersonate="chrome")
    return None


def _close_session(session):
    if session is not None:
        try:
            session.close()
        except Exception:
            pass


def _is_soft_block_html(html, status_code=200):
    if status_code in (403, 429, 503):
        return True
    if not html or len(html.strip()) < 500:
        return True
    low = html[:8000].lower()
    return any(marker in low for marker in SOFT_BLOCK_MARKERS)


def _sleep_jitter(low, high):
    time.sleep(random.uniform(low, high))

# Formato de ticker B3: 1 letra + 3 alfanuméricos + 1-2 dígitos + opcional 1 letra
# Corrige o bug anterior que rejeitava B3SA3, SPG211 e G2DI33.
TICKER_RE = re.compile(r'^[A-Z][A-Z0-9]{3}\d{1,2}[A-Z]?$')


def read_tickers():
    if not os.path.exists(TICKERS_FILE):
        print(f"⚠️ Arquivo {TICKERS_FILE} não encontrado.")
        return []
    with open(TICKERS_FILE, "r", encoding="utf-8") as f:
        tickers = []
        seen = set()
        for line in f:
            t = line.strip().upper()
            if not t or t.startswith("#"):
                continue
            if t not in seen:
                seen.add(t)
                tickers.append(t)
        return tickers


def read_estado_anterior():
    """Carrega o fiis.json anterior para preservar campos de baixa frequência
    (nome, VPA, CNPJ, proventos, cooldowns de miss) entre execuções."""
    if not os.path.exists(OUTPUT_FILE):
        return {}
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        return data.get("fiis", {})
    except Exception as e:
        print(f"⚠️ Não foi possível ler o estado anterior de {OUTPUT_FILE}: {e}")
        return {}


def _first_not_none(*valores):
    for v in valores:
        if v is not None:
            return v
    return None


def _first_positive(*valores):
    """Retorna o primeiro valor numérico > 0 na ordem de prioridade."""
    for v in valores:
        if v is not None and v > 0:
            return v
    return 0.0


def _dias_desde(data_str, hoje):
    if not data_str:
        return None
    try:
        dt = datetime.strptime(data_str, "%Y-%m-%d")
        return (hoje - dt).days
    except ValueError:
        return None


def _is_fiagro_symbol(symbol, i10=None, prev=None):
    if symbol in KNOWN_FIAGROS:
        return True
    if i10:
        seg = (i10.get("segmento") or "").lower()
        if "fiagro" in seg:
            return True
    if prev:
        if (prev.get("tipo_ativo") or "").lower() == "fiagro":
            return True
        if "fiagro" in (prev.get("segmento") or "").lower():
            return True
    return False


def _detectar_tipo_ativo(symbol, i10=None, prev=None):
    if _is_fiagro_symbol(symbol, i10, prev):
        return "fiagro"
    if symbol in STOCK_UNITS:
        return "acao"
    if symbol.endswith("11") or symbol.endswith("11B"):
        return "fii"
    return "acao"


# --------------------------------------------------------------------------
# Helpers de parsing compartilhados
# --------------------------------------------------------------------------
def _to_float_br(txt):
    """Converte '1.234,56' ou '8,50%' (formato BR) para float. '-' vira 0.0."""
    if not txt:
        return 0.0
    txt = txt.replace(".", "").replace(",", ".").replace("%", "").strip()
    try:
        return float(txt)
    except ValueError:
        return 0.0


def _to_float_br_com_unidade(valor_txt, unidade_txt):
    base = _to_float_br(valor_txt)
    if not unidade_txt:
        return base
    u = unidade_txt.strip().lower()
    if u.startswith("bilh"):
        return base * 1_000_000_000
    if u.startswith("milh"):
        return base * 1_000_000
    if u.startswith("mil"):
        return base * 1_000
    return base


def _get_flat_text(html):
    """Converte HTML em texto corrido removendo scripts/styles tanto com
    BeautifulSoup quanto no fallback regex."""
    if HAS_BS4:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = soup.get_text(separator=" ")
    else:
        cleaned = re.sub(
            r"<(script|style|noscript)[^>]*>.*?</\1>",
            " ",
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        text = re.sub(r"<[^>]+>", " ", cleaned)
    return re.sub(r"\s+", " ", text).strip()


def _extract_after(text, label_pattern, value_pattern, window=300):
    m = re.search(label_pattern, text, re.IGNORECASE)
    if not m:
        return None
    trecho = text[m.end():m.end() + window]
    v = re.search(value_pattern, trecho, re.IGNORECASE)
    return v.group(1) if v else None


def _http_get(url, session=None, referer="", use_curl_cffi=True):
    if use_curl_cffi and HAS_CURL_CFFI:
        hdrs = dict(CFFI_HTML_HEADERS)
        if referer:
            hdrs["Referer"] = referer
        if session is not None:
            resp = session.get(url, headers=hdrs, timeout=SCRAPE_TIMEOUT)
        else:
            resp = cffi_requests.get(url, headers=hdrs, timeout=SCRAPE_TIMEOUT, impersonate="chrome")
        status = getattr(resp, "status_code", 200)
        if status in (403, 429, 503):
            raise BlockedError(f"HTTP {status}", status_code=status)
        if status >= 400:
            raise urllib.error.HTTPError(url, status, f"HTTP {status}", hdrs, None)
        text = resp.text
        if _is_soft_block_html(text, status):
            raise BlockedError("Desafio WAF/Cloudflare ou resposta bloqueada", status_code=status)
        return text

    hdrs = dict(HEADERS)
    if referer:
        hdrs["Referer"] = referer
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=SCRAPE_TIMEOUT) as response:
            raw = response.read()
            text = raw.decode("utf-8", errors="ignore")
            if _is_soft_block_html(text, 200):
                raise BlockedError("Desafio WAF/Cloudflare ou resposta bloqueada", status_code=200)
            return text
    except urllib.error.HTTPError as e:
        if e.code in (403, 429, 503):
            raise BlockedError(f"HTTP {e.code}", status_code=e.code)
        raise


# --------------------------------------------------------------------------
# FONTE 1 (primária): Fundamentus em lote -> 2 requisições cobrem ~975 ativos
# (FIIs, Fiagros e Ações).
# --------------------------------------------------------------------------
def _extrair_tabela_resultado(html):
    if HAS_BS4:
        try:
            soup = BeautifulSoup(html, "html.parser")
            tabela = soup.find("table", {"id": "resultado"})
            if tabela is not None:
                return str(tabela)
        except Exception:
            pass

    m = re.search(r'<table[^>]*\bid=["\']resultado["\'][^>]*>(.*?)</table>', html, re.DOTALL)
    if m:
        return m.group(1)

    m = re.search(r"<table[^>]*>(.*?)</table>", html, re.DOTALL)
    return m.group(1) if m else None


def _alerta_se_poucos_resultados(rotulo, quantidade, minimo_esperado):
    if quantidade < minimo_esperado:
        print(
            f"  🚨 ALERTA: só {quantidade} {rotulo} extraídos do Fundamentus "
            f"(esperado > {minimo_esperado}). Verifique se o layout mudou."
        )


FUNDAMENTUS_TIMEOUT = int(os.environ.get("FUNDAMENTUS_TIMEOUT", "25"))
FUNDAMENTUS_TENTATIVAS = int(os.environ.get("FUNDAMENTUS_TENTATIVAS", "3"))


def _fetch_fundamentus_html(url, session=None):
    ultimo_erro = None
    for tentativa in range(1, FUNDAMENTUS_TENTATIVAS + 1):
        usar_cffi = HAS_CURL_CFFI
        try:
            if usar_cffi:
                hdrs = {**CFFI_HTML_HEADERS, "Referer": "https://www.fundamentus.com.br/"}
                if session is not None:
                    resp = session.get(url, headers=hdrs, timeout=FUNDAMENTUS_TIMEOUT)
                else:
                    resp = cffi_requests.get(
                        url, headers=hdrs, timeout=FUNDAMENTUS_TIMEOUT, impersonate="chrome"
                    )
                status = getattr(resp, "status_code", 200)
                if status in (403, 429, 503):
                    raise BlockedError(f"HTTP {status}", status_code=status)
                resp.raise_for_status()
                raw = resp.content
                if _is_soft_block_html(raw.decode("iso-8859-1", errors="ignore"), status):
                    raise BlockedError("Página de bloqueio/WAF no Fundamentus", status_code=status)
                return raw
            hdrs = {**HEADERS, "Referer": "https://www.fundamentus.com.br/"}
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=FUNDAMENTUS_TIMEOUT) as response:
                return response.read()
        except Exception as e:
            ultimo_erro = e
            metodo = "curl_cffi" if usar_cffi else "urllib"
            print(f"    ⏳ Tentativa {tentativa}/{FUNDAMENTUS_TENTATIVAS} ({metodo}) falhou: {e}")
            if tentativa < FUNDAMENTUS_TENTATIVAS:
                time.sleep(2 * tentativa + random.uniform(0.2, 0.8))
    raise ultimo_erro


def fetch_fundamentus_fiis(session=None):
    url = "https://www.fundamentus.com.br/fii_resultado.php"
    try:
        raw = _fetch_fundamentus_html(url, session=session)
    except Exception as e:
        print(f"  ❌ Erro ao acessar Fundamentus (FIIs/Fiagros) após {FUNDAMENTUS_TENTATIVAS} tentativas: {e}")
        return {}

    html = raw.decode("iso-8859-1", errors="ignore")
    table_html = _extrair_tabela_resultado(html)
    if table_html is None:
        print("  ⚠️ Tabela #resultado de FIIs não localizada no Fundamentus.")
        return {}

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.DOTALL)
    result = {}

    for row in rows:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
        if len(cells) < 13:
            continue
        clean = [re.sub(r"<[^>]+>", "", c).strip() for c in cells]

        papel = clean[0].upper()
        if not TICKER_RE.match(papel):
            continue

        result[papel] = {
            "segmento": clean[1].strip() or "",
            "preco": _to_float_br(clean[2]),
            "dy_12m_pct": _to_float_br(clean[4]),
            "p_vp": _to_float_br(clean[5]),
            "valor_mercado": _to_float_br(clean[6]),
            "vacancia_pct": _to_float_br(clean[12]),
        }

    print(f"  ✅ {len(result)} FIIs/Fiagros lidos do Fundamentus.")
    _alerta_se_poucos_resultados("FIIs/Fiagros", len(result), minimo_esperado=300)
    return result


def fetch_fundamentus_acoes(session=None):
    url = "https://www.fundamentus.com.br/resultado.php"
    try:
        raw = _fetch_fundamentus_html(url, session=session)
    except Exception as e:
        print(f"  ❌ Erro ao acessar Fundamentus (ações) após {FUNDAMENTUS_TENTATIVAS} tentativas: {e}")
        return {}

    html = raw.decode("iso-8859-1", errors="ignore")
    table_html = _extrair_tabela_resultado(html)
    if table_html is None:
        print("  ⚠️ Tabela #resultado de ações não localizada no Fundamentus.")
        return {}

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.DOTALL)
    result = {}

    for row in rows:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
        if len(cells) < 19:
            continue
        clean = [re.sub(r"<[^>]+>", "", c).strip() for c in cells]

        papel = clean[0].upper()
        if not TICKER_RE.match(papel):
            continue

        result[papel] = {
            "preco": _to_float_br(clean[1]),
            "p_l": _to_float_br(clean[2]),
            "p_vp": _to_float_br(clean[3]),
            "dy_12m_pct": _to_float_br(clean[5]),
            "valor_mercado": _to_float_br(clean[18]),
        }

    print(f"  ✅ {len(result)} ações lidas do Fundamentus.")
    _alerta_se_poucos_resultados("ações", len(result), minimo_esperado=300)
    return result


def fetch_fundamentus_all():
    session = _new_session()
    try:
        print("  🔎 Buscando FIIs/Fiagros em lote...")
        fiis = fetch_fundamentus_fiis(session=session)
        _sleep_jitter(0.35, 0.75)
        print("  🔎 Buscando ações em lote...")
        acoes = fetch_fundamentus_acoes(session=session)
    finally:
        _close_session(session)

    combined = dict(acoes)
    combined.update(fiis)  # em colisão rara, tabela de fundos prevalece
    return combined


# --------------------------------------------------------------------------
# FONTE 2: Investidor10 (scraping inteligente por janela) -> fornece nome,
# segmento real (incluindo "Fiagros"), VPA, DY real de Fiagros, CNPJ e
# histórico de proventos 12M.
# --------------------------------------------------------------------------
PROVENTO_LINHA_RE = re.compile(
    r"([A-ZÀ-Ú][A-Za-zÀ-ú\.]*(?:\s+[A-ZÀ-Ú][A-Za-zÀ-ú\.]*){0,2})\s+"
    r"(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s+(\d+,\d+)"
)

TIPOS_NAO_MONETARIOS = {
    "bonificacao", "bonificação",
    "desdobramento", "desdobro",
    "grupamento",
    "direito de subscricao", "direito de subscrição",
    "subscricao", "subscrição",
}


def _is_provento_monetario(tipo_txt):
    tipo_norm = tipo_txt.strip().lower()
    for a, b in (
        ("á", "a"), ("ã", "a"), ("â", "a"),
        ("é", "e"), ("ê", "e"), ("í", "i"),
        ("ó", "o"), ("õ", "o"), ("ô", "o"),
        ("ú", "u"), ("ç", "c"),
    ):
        tipo_norm = tipo_norm.replace(a, b)
    for termo in TIPOS_NAO_MONETARIOS:
        termo_norm = termo
        for a, b in (
            ("á", "a"), ("ã", "a"), ("â", "a"),
            ("é", "e"), ("ê", "e"), ("í", "i"),
            ("ó", "o"), ("õ", "o"), ("ô", "o"),
            ("ú", "u"), ("ç", "c"),
        ):
            termo_norm = termo_norm.replace(a, b)
        if termo_norm in tipo_norm:
            return False
    return True


def _parse_investidor10_proventos(text, max_meses=15):
    grupos = OrderedDict()
    for tipo, dcom_txt, dpag_txt, valor_txt in PROVENTO_LINHA_RE.findall(text):
        if not _is_provento_monetario(tipo):
            continue
        try:
            dcom = datetime.strptime(dcom_txt, "%d/%m/%Y")
            dpag = datetime.strptime(dpag_txt, "%d/%m/%Y")
        except ValueError:
            continue
        valor = _to_float_br(valor_txt)
        if valor <= 0:
            continue
        chave_mes = dcom.strftime("%Y-%m")
        g = grupos.setdefault(chave_mes, {"valor": 0.0, "data_com": dcom, "data_pagamento": dpag})
        g["valor"] += valor
        if dcom < g["data_com"]:
            g["data_com"] = dcom
        if dpag > g["data_pagamento"]:
            g["data_pagamento"] = dpag

    if not grupos:
        return []

    ordenado = sorted(grupos.values(), key=lambda g: g["data_com"], reverse=True)
    return [
        {
            "valor_por_cota": round(g["valor"], 6),
            "data_com": g["data_com"].strftime("%Y-%m-%d"),
            "data_pagamento": g["data_pagamento"].strftime("%Y-%m-%d"),
        }
        for g in ordenado[:max_meses]
    ]


def _parse_investidor10_html(html):
    text = _get_flat_text(html)

    preco_txt = (
        _extract_after(text, r"VALOR DA COTA", r"R\$\s*([\d\.,]+)")
        or _extract_after(text, r"Cota[çc][ãa]o\s+R\$", r"([\d\.,]+)", window=20)
        or _extract_after(text, r"\bCOTAÇÃO\b", r"R\$\s*([\d\.,]+)")
    )
    dy_12m = (
        _extract_after(text, r"DY\s*\(12M\)", r"([\d,]+)\s*%")
        or _extract_after(text, r"DY\s+atual\s*:", r"([\d,]+)\s*%")
    )
    p_vp = _extract_after(text, r"\bP\s*/\s*VP\b", r"([\d,]+)")
    vacancia = _extract_after(text, r"VAC[ÂA]NCIA\b", r"([\d,]+)\s*%")
    p_l = _extract_after(text, r"\bP\s*/\s*L\b", r"([\d,]+)", window=20)

    # Regex ancorada nos dois extremos para NÃO casar "Tipo/Segmento" do menu superior!
    m_seg = re.search(
        r"\bSEGMENTO\s+([A-Za-zÀ-ú/ \-]+?)\s+(?:TIPO DE FUNDO|PRAZO)",
        text,
        re.IGNORECASE,
    )
    segmento = m_seg.group(1).strip(" -") if m_seg else None

    setor_atuacao_acao = None
    if not segmento:
        m_setor = re.search(
            r"\bSetor\s+([A-Za-zÀ-ú,\-/ ]+?)\s+Segmento\s+([A-Za-zÀ-ú,\-/ ]+?)"
            r"(?:\s+Regi[oõ]es|\s+PRODUÇÃO|\s+negócios|\s{2,}|\.)",
            text,
        )
        if m_setor:
            segmento = m_setor.group(1)
            setor_atuacao_acao = m_setor.group(2).strip()

    vpa_txt = (
        _extract_after(text, r"VAL\.\s*PATRIMONIAL\s*P/\s*COTA", r"R\$\s*([\d\.,]+)", window=35)
        or _extract_after(text, r"\bVPA\b", r"([\d,]+)", window=20)
    )

    vp_match = re.search(
        r"(?<!P/ )VALOR PATRIMONIAL\D{0,20}?R\$\s*([\d\.,]+)\s*(Bilh\w*|Milh\w*|Mil\b)?",
        text,
        re.IGNORECASE,
    ) or re.search(
        r"Patrim[oô]nio\s+L[ií]quido\D{0,20}?R\$\s*([\d\.,]+)\s*(Bilh\w*|Milh\w*|Mil\b)?",
        text,
        re.IGNORECASE,
    )
    valor_mercado = 0.0
    if vp_match:
        valor_mercado = _to_float_br_com_unidade(vp_match.group(1), vp_match.group(2))

    # CNPJ (14 dígitos) — usado pelo scraper_comunicados.py na API oficial FNET/B3
    cnpj_digits = ""
    m_cnpj = re.search(r"(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})", text)
    if m_cnpj:
        cnpj_digits = re.sub(r"\D", "", m_cnpj.group(1))

    nome = ""
    if HAS_BS4:
        try:
            soup = BeautifulSoup(html, "html.parser")
            h2 = soup.find("h2", class_="name-company") or soup.find("h2")
            if h2 and h2.get_text(strip=True):
                nome = h2.get_text(strip=True)
        except Exception:
            pass
    if not nome:
        h2_m = re.search(r'<h2[^>]*class="[^"]*name-company[^"]*"[^>]*>(.*?)</h2>', html, re.DOTALL | re.IGNORECASE)
        if h2_m:
            nome = re.sub(r"<[^>]+>", "", h2_m.group(1)).strip()

    resultado = {}
    if nome:
        resultado["nome"] = nome
    if preco_txt:
        resultado["preco"] = _to_float_br(preco_txt)
    if dy_12m is not None:
        resultado["dy_12m_pct"] = _to_float_br(dy_12m)
    if p_vp:
        resultado["p_vp"] = _to_float_br(p_vp)
    if p_l:
        resultado["p_l"] = _to_float_br(p_l)
    if vacancia is not None:
        resultado["vacancia_pct"] = _to_float_br(vacancia)
    if segmento:
        resultado["segmento"] = segmento.strip(" -")
    if setor_atuacao_acao:
        resultado["setor_atuacao"] = setor_atuacao_acao
    if vpa_txt:
        resultado["vpa"] = _to_float_br(vpa_txt)
    if valor_mercado:
        resultado["valor_mercado"] = valor_mercado
    if cnpj_digits:
        resultado["cnpj"] = cnpj_digits

    proventos = _parse_investidor10_proventos(text)
    if proventos:
        resultado["proventos_12m"] = proventos
        resultado["ultimo_provento"] = proventos[0]

    return resultado


def fetch_investidor10_fii(ticker, session=None):
    # Ações vão direto para /acoes/ evitando 404 desnecessário em /fiis/
    if ticker not in KNOWN_FIAGROS and ticker in STOCK_UNITS:
        urls = (("acao", f"https://investidor10.com.br/acoes/{ticker.lower()}/"),)
    elif ticker not in KNOWN_FIAGROS and not (ticker.endswith("11") or ticker.endswith("11B")):
        urls = (
            ("acao", f"https://investidor10.com.br/acoes/{ticker.lower()}/"),
            ("fii", f"https://investidor10.com.br/fiis/{ticker.lower()}/"),
        )
    else:
        urls = (
            ("fii", f"https://investidor10.com.br/fiis/{ticker.lower()}/"),
            ("acao", f"https://investidor10.com.br/acoes/{ticker.lower()}/"),
        )

    ultimo_erro = None
    for kind, url in urls:
        referer = "https://investidor10.com.br/fiis/" if kind == "fii" else "https://investidor10.com.br/acoes/"
        try:
            html = _http_get(url, session=session, referer=referer)
        except BlockedError:
            raise
        except Exception as e:
            ultimo_erro = e
            continue

        resultado = _parse_investidor10_html(html)
        if resultado:
            return resultado

    if ultimo_erro:
        print(f"    ❌ [i10] {ticker} não encontrado: {ultimo_erro}")
    else:
        print(f"    ⚠️ [i10] {ticker} respondeu mas sem dados reconhecíveis.")
    return {}


def _dia_tipico_do_mes(ultimo_provento):
    if not ultimo_provento or not ultimo_provento.get("data_com"):
        return None
    try:
        return int(ultimo_provento["data_com"].split("-")[2])
    except (ValueError, IndexError, TypeError):
        return None


def _distancia_dias_no_mes(dia_a, dia_b):
    diff = abs(dia_a - dia_b)
    return min(diff, 31 - diff)


def precisa_checar_investidor10(ticker, estado_anterior, hoje):
    prev = estado_anterior.get(ticker)
    if not prev:
        return True  # ativo novo (ex: Fiagros) — sempre semeia imediatamente

    # Se é Fiagro conhecido e ainda não tem CNPJ (para FNET) ou tipo_ativo, semeia agora
    if ticker in KNOWN_FIAGROS and (not prev.get("cnpj") or not prev.get("tipo_ativo")):
        return True

    ultima_checagem_str = prev.get(f"_chk_{FONTE_INVESTIDOR10}")
    if not ultima_checagem_str:
        return True

    dias = _dias_desde(ultima_checagem_str, hoje)
    if dias is None:
        return True
    if dias <= 0:
        return False  # já checado hoje — evita raspagem duplicada na checagem das 04h ou re-execução
    if dias >= CHECAGEM_SEGURANCA_DIAS:
        return True

    dia_tipico = _dia_tipico_do_mes(prev.get("ultimo_provento"))
    if dia_tipico is not None and _distancia_dias_no_mes(hoje.day, dia_tipico) <= JANELA_DIAS_PROVENTO:
        return True

    return False


def fetch_investidor10_all(tickers, estado_anterior, hoje):
    if not ENABLE_INVESTIDOR10:
        print("  ⏭️  ENABLE_INVESTIDOR10=false — pulando Investidor10.")
        return {}, set()

    selecionados = [t for t in tickers if precisa_checar_investidor10(t, estado_anterior, hoje)]
    print(f"  🔎 {len(selecionados)} de {len(tickers)} tickers estão na janela de checagem hoje...")
    if not selecionados:
        return {}, set()

    result = {}
    checados = set()
    ok = 0
    consecutive_blocks = 0
    session = _new_session()
    try:
        for idx, t in enumerate(selecionados, 1):
            try:
                dados = fetch_investidor10_fii(t, session=session)
                consecutive_blocks = 0
                checados.add(t)
                if dados:
                    result[t] = dados
                    ok += 1
            except BlockedError as be:
                consecutive_blocks += 1
                # NÃO adiciona em `checados`: o ticker volta a ser tentado na próxima janela
                print(
                    f"    🛡️ [i10] Bloqueio/rate-limit em {t} ({be}) "
                    f"[{consecutive_blocks}/{MAX_CONSECUTIVE_BLOCKS}] — preservando cache.",
                    flush=True,
                )
                if consecutive_blocks >= MAX_CONSECUTIVE_BLOCKS:
                    print(
                        f"  🚨 Disjuntor Investidor10 acionado após {consecutive_blocks} bloqueios "
                        f"seguidos. Encerrando etapa educadamente e preservando 100% do cache.",
                        flush=True,
                    )
                    break
                backoff = 4.0 if consecutive_blocks <= 2 else 10.0
                time.sleep(backoff + random.uniform(0.5, 1.5))
                continue

            if idx % 25 == 0 or idx == len(selecionados):
                print(f"    ... [i10] {idx}/{len(selecionados)} checados ({ok} ok)", flush=True)
            _sleep_jitter(SCRAPE_SLEEP_MIN, SCRAPE_SLEEP_MAX)
    finally:
        _close_session(session)

    print(f"  ✅ {ok} de {len(selecionados)} resolvidos via Investidor10.")
    return result, checados


# --------------------------------------------------------------------------
# FONTE 3 (fallback gratuito): Yahoo Finance (.SA) — sem chave, sem limite
# mensal. Roda apenas pros tickers que ficaram sem preço após Fundamentus +
# Investidor10 (e fora do cooldown de miss). Com failover query1 <-> query2,
# sessão curl_cffi coerente e disjuntor de 429!
# --------------------------------------------------------------------------
YAHOO_HOSTS = (
    "https://query1.finance.yahoo.com",
    "https://query2.finance.yahoo.com",
)


def fetch_yahoo_single(ticker, session=None, prefer_host_idx=0):
    host_order = [prefer_host_idx % len(YAHOO_HOSTS), (prefer_host_idx + 1) % len(YAHOO_HOSTS)]
    blocked_all = True

    for attempt_pos, h_idx in enumerate(host_order):
        url = f"{YAHOO_HOSTS[h_idx]}/v8/finance/chart/{ticker}.SA?range=5d&interval=1d"
        try:
            if HAS_CURL_CFFI:
                if session is not None:
                    resp = session.get(url, headers=CFFI_JSON_HEADERS, timeout=SCRAPE_TIMEOUT)
                else:
                    resp = cffi_requests.get(
                        url, headers=CFFI_JSON_HEADERS, timeout=SCRAPE_TIMEOUT, impersonate="chrome"
                    )
                status = getattr(resp, "status_code", 200)
                if status in (403, 429, 503):
                    if attempt_pos == 0:
                        time.sleep(1.5)
                        continue
                    raise BlockedError(f"Yahoo HTTP {status}", status_code=status)
                if status >= 400:
                    blocked_all = False
                    return None, h_idx
                data = resp.json()
            else:
                req = urllib.request.Request(
                    url,
                    headers={**HEADERS, "Accept": "application/json,text/plain,*/*"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=SCRAPE_TIMEOUT) as response:
                        data = json.loads(response.read().decode("utf-8"))
                except urllib.error.HTTPError as he:
                    if he.code in (403, 429, 503):
                        if attempt_pos == 0:
                            time.sleep(1.5)
                            continue
                        raise BlockedError(f"Yahoo HTTP {he.code}", status_code=he.code)
                    blocked_all = False
                    return None, h_idx

            blocked_all = False
            chart = data.get("chart") or {}
            results = chart.get("result") or []
            if not results:
                return None, h_idx
            meta = results[0].get("meta") or {}
            price = float(meta.get("regularMarketPrice") or 0.0)
            if price <= 0.0:
                return None, h_idx
            nome = (meta.get("longName") or meta.get("shortName") or "").strip()
            return {"preco": round(price, 4), "nome": nome}, h_idx

        except BlockedError:
            raise
        except Exception:
            blocked_all = False
            if attempt_pos == 0:
                continue
            return None, h_idx

    if blocked_all:
        raise BlockedError("Yahoo bloqueado em query1 e query2")
    return None, prefer_host_idx


def fetch_yahoo_fallback(tickers, estado_anterior, hoje):
    if not ENABLE_YAHOO or not tickers:
        return {}, set()

    elegiveis = []
    pulados_cooldown = 0
    for t in tickers:
        prev = estado_anterior.get(t, {})
        dias_miss = _dias_desde(prev.get(f"_miss_{FONTE_YAHOO}"), hoje)
        if dias_miss is not None and dias_miss < YAHOO_MISS_COOLDOWN_DAYS:
            pulados_cooldown += 1
            continue
        elegiveis.append(t)

    print(
        f"  🌐 Yahoo Finance (.SA): consultando {len(elegiveis)} tickers "
        f"({pulados_cooldown} em cooldown de {YAHOO_MISS_COOLDOWN_DAYS}d)..."
    )
    if not elegiveis:
        return {}, set()

    yahoo_data = {}
    misses = set()
    preferred_host_idx = 0
    consecutive_blocks = 0
    session = _new_session()
    try:
        for t in elegiveis:
            try:
                res, preferred_host_idx = fetch_yahoo_single(
                    t, session=session, prefer_host_idx=preferred_host_idx
                )
                consecutive_blocks = 0
                if res and res.get("preco", 0.0) > 0:
                    yahoo_data[t] = res
                else:
                    misses.add(t)
            except BlockedError as be:
                consecutive_blocks += 1
                # Não adiciona em misses (não queima cooldown de 7d em 429 transitório)
                print(
                    f"    🛡️ [yahoo] Rate-limit em {t} ({be}) "
                    f"[{consecutive_blocks}/{MAX_CONSECUTIVE_BLOCKS}]",
                    flush=True,
                )
                if consecutive_blocks >= MAX_CONSECUTIVE_BLOCKS:
                    print(
                        "  🚨 Disjuntor Yahoo acionado após bloqueios seguidos. Preservando cache.",
                        flush=True,
                    )
                    break
                time.sleep(3.0 if consecutive_blocks <= 2 else 8.0)
                continue
            _sleep_jitter(YAHOO_SLEEP_MIN, YAHOO_SLEEP_MAX)
    finally:
        _close_session(session)

    print(f"  ✅ {len(yahoo_data)} de {len(elegiveis)} resolvidos via Yahoo Finance (grátis).")
    return yahoo_data, misses


# --------------------------------------------------------------------------
# FONTE 4 (último recurso / emergência): brapi.dev
# Só roda para tickers que permaneceram SEM preço após Fundamentus,
# Investidor10 e Yahoo Finance, respeitando cooldown de 14 dias em falhas e
# teto diário (BRAPI_FALLBACK_MAX_TICKERS=15) para proteger a cota de 1.000/mês.
# --------------------------------------------------------------------------
def fetch_brapi_batch(batch_tickers):
    if not batch_tickers:
        return {}

    tickers_str = ",".join(batch_tickers)
    token_param = f"&token={BRAPI_TOKEN}" if BRAPI_TOKEN else ""
    url = f"https://brapi.dev/api/quote/{tickers_str}?fundamental=true{token_param}"

    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=SCRAPE_TIMEOUT) as response:
            data = json.loads(response.read().decode("utf-8"))
            results = data.get("results", [])
            output = {}
            for item in results:
                symbol = item.get("symbol", "").upper()
                if not symbol:
                    continue
                preco = float(item.get("regularMarketPrice") or 0.0)
                if preco <= 0.0:
                    continue
                output[symbol] = {
                    "nome": item.get("longName") or item.get("shortName") or symbol,
                    "preco": preco,
                    "segmento_brapi": item.get("sector") or "",
                }
            return output
    except Exception as e:
        print(f"  ❌ Erro brapi [{tickers_str}]: {e}")
        return {}


def fetch_brapi_fallback(tickers, estado_anterior, hoje):
    if not tickers:
        return {}, set()

    elegiveis = []
    pulados_cooldown = 0
    for t in tickers:
        prev = estado_anterior.get(t, {})
        dias_miss = _dias_desde(prev.get(f"_miss_{FONTE_BRAPI}"), hoje)
        if dias_miss is not None and dias_miss < BRAPI_MISS_COOLDOWN_DAYS:
            pulados_cooldown += 1
            continue
        elegiveis.append(t)

    if len(elegiveis) > BRAPI_FALLBACK_MAX_TICKERS:
        print(
            f"  🛡️ Proteção de cota Brapi: limitando de {len(elegiveis)} para "
            f"{BRAPI_FALLBACK_MAX_TICKERS} tickers (priorizando ativos sem cache)."
        )
        elegiveis = sorted(elegiveis, key=lambda t: t in estado_anterior)[:BRAPI_FALLBACK_MAX_TICKERS]

    if not elegiveis:
        print(
            f"  ✅ 0 requisições necessárias na Brapi "
            f"({pulados_cooldown} em cooldown de {BRAPI_MISS_COOLDOWN_DAYS}d)."
        )
        return {}, set()

    print(
        f"  🔁 Brapi (último recurso): consultando {len(elegiveis)} tickers "
        f"({pulados_cooldown} pulados por cooldown)..."
    )
    brapi_data = {}
    misses = set()
    for t in elegiveis:
        res = fetch_brapi_batch([t])
        if t in res and res[t].get("preco", 0.0) > 0:
            brapi_data[t] = res[t]
        else:
            misses.add(t)
        time.sleep(0.3)

    print(f"  └─ {len(brapi_data)} de {len(elegiveis)} resolvidos via Brapi ({len(misses)} misses → cooldown {BRAPI_MISS_COOLDOWN_DAYS}d).")
    return brapi_data, misses


# --------------------------------------------------------------------------
# MERGE: combina Fundamentus + Investidor10 + Yahoo Finance + Brapi + cache.
# Regras especiais para Fiagros:
#   - tipo_ativo = "fiagro", segmento = "Fiagro", setor_atuacao = "Agronegócio"
#   - dy_12m prioriza Investidor10 / proventos_12m reais porque o Fundamentus
#     devolve 0,00% (ou DY parcial incorreto) para quase todos os Fiagros.
# --------------------------------------------------------------------------
def _calcular_dy_por_proventos(proventos_12m, preco):
    if not proventos_12m or not preco or preco <= 0:
        return 0.0
    soma = sum(float(p.get("valor_por_cota") or 0.0) for p in proventos_12m[:12])
    if soma <= 0:
        return 0.0
    return round((soma / preco) * 100.0, 2)


def merge_data(
    tickers,
    fundamentus_data,
    inv10_data,
    checados_i10,
    yahoo_data,
    misses_yahoo,
    brapi_data,
    misses_brapi,
    estado_anterior,
    hoje_str,
):
    merged = {}

    for symbol in tickers:
        f = fundamentus_data.get(symbol, {})
        i10 = inv10_data.get(symbol, {})
        y = yahoo_data.get(symbol, {})
        b = brapi_data.get(symbol, {})
        prev = estado_anterior.get(symbol, {})

        tipo_ativo = _detectar_tipo_ativo(symbol, i10, prev)
        is_fiagro = tipo_ativo == "fiagro"

        preco = _first_positive(
            f.get("preco"),
            y.get("preco"),
            b.get("preco"),
            i10.get("preco"),
            prev.get("preco"),
        )
        nome = i10.get("nome") or b.get("nome") or y.get("nome") or prev.get("nome") or symbol

        p_vp = _first_positive(f.get("p_vp"), i10.get("p_vp"), prev.get("p_vp"))
        p_l = _first_not_none(f.get("p_l"), i10.get("p_l"), prev.get("p_l")) or 0.0
        vacancia = _first_not_none(f.get("vacancia_pct"), i10.get("vacancia_pct"), prev.get("vacancia_fisica")) or 0.0
        patrimonio = _first_positive(
            f.get("valor_mercado"),
            i10.get("valor_mercado"),
            prev.get("patrimonio_liquido"),
        )

        proventos_12m = i10.get("proventos_12m") or prev.get("proventos_12m")

        # Cálculo seguro de DY 12M (impede 0.0 / DY parcial do Fundamentus de apagar DY real de Fiagros)
        if is_fiagro:
            dy_i10 = i10.get("dy_12m_pct")
            dy_calc = _calcular_dy_por_proventos(proventos_12m, preco)
            if dy_i10 is not None and dy_i10 > 0:
                dy_12m = float(dy_i10)
            elif symbol in checados_i10 and dy_i10 == 0.0 and dy_calc == 0.0:
                dy_12m = 0.0
            else:
                dy_12m = _first_positive(prev.get("dy_12m"), dy_calc, f.get("dy_12m_pct"))
        else:
            dy_f = f.get("dy_12m_pct")
            dy_i10 = i10.get("dy_12m_pct")
            dy_calc = _calcular_dy_por_proventos(proventos_12m, preco)
            # Se o DY do Fundamentus estiver visivelmente truncado (< 50% do DY real dos proventos)
            # e o Investidor10 trouxer o DY completo (ex: BTAL11), prioriza o Investidor10.
            f_parece_truncado = (
                dy_f is not None and dy_f > 0 and dy_calc > 0 and dy_f < (dy_calc * 0.5)
            )
            if f_parece_truncado and dy_i10 is not None and dy_i10 > 0:
                dy_12m = float(dy_i10)
            elif f_parece_truncado and prev.get("dy_12m") and prev.get("dy_12m") >= (dy_calc * 0.5):
                dy_12m = float(prev["dy_12m"])
            elif dy_f is not None and dy_f > 0:
                dy_12m = float(dy_f)
            elif dy_i10 is not None and dy_i10 > 0:
                dy_12m = float(dy_i10)
            elif symbol in checados_i10 and dy_i10 == 0.0 and (dy_f is None or dy_f == 0.0):
                dy_12m = 0.0
            else:
                dy_12m = float(_first_positive(prev.get("dy_12m"), dy_f, dy_i10))

        # Segmento e setor de atuação
        if is_fiagro:
            segmento = "Fiagro"
            setor_atuacao = "Agronegócio"
        else:
            f_seg = (f.get("segmento") or "").strip()
            i10_seg = (i10.get("segmento") or "").strip()
            # Para FIIs, se Fundamentus vier genérico ("Outros"/"Multicategoria") e Investidor10 trouxer segmento real, prefere Investidor10
            if f_seg.lower() in ("", "outros", "multicategoria") and i10_seg:
                segmento = i10_seg
            else:
                segmento = f_seg or i10_seg or b.get("segmento_brapi") or prev.get("segmento") or ""
            setor_atuacao = i10.get("setor_atuacao") or prev.get("setor_atuacao") or segmento

        # VPA (com guarda de sanidade contra bugs upstream de "1 cota emitida", ex: BRFT11)
        vpa_i10 = i10.get("vpa")
        vpa_i10_valido = bool(
            vpa_i10 and vpa_i10 > 0 and (preco <= 0 or vpa_i10 <= preco * 50.0)
        )
        if vpa_i10_valido:
            vpa = round(float(vpa_i10), 2)
        elif prev.get("valor_patrimonial_cota") and prev.get("valor_patrimonial_cota") > 0 and (preco <= 0 or prev.get("valor_patrimonial_cota") <= preco * 50.0):
            vpa = float(prev["valor_patrimonial_cota"])
        elif p_vp > 0 and preco > 0:
            vpa = round(preco / p_vp, 2)
        else:
            vpa = 0.0

        tem_preco = preco > 0
        tem_fundamentos = bool(f) or bool(i10) or bool(y) or bool(b) or bool(prev.get("dados_completos"))

        fontes = []
        if f:
            fontes.append(FONTE_FUNDAMENTUS)
        if i10:
            fontes.append(FONTE_INVESTIDOR10)
        if y:
            fontes.append(FONTE_YAHOO)
        if b:
            fontes.append(FONTE_BRAPI)
        fonte = "+".join(fontes) if fontes else prev.get("fonte_dados", "indisponivel")

        registro = {
            "nome": nome,
            "tipo_ativo": tipo_ativo,
            "segmento": segmento,
            "setor_atuacao": setor_atuacao,
            "preco": round(float(preco), 4),
            "p_vp": round(float(p_vp), 4),
            "p_l": round(float(p_l), 4),
            "valor_patrimonial_cota": vpa,
            "dy_12m": round(float(dy_12m), 2),
            "dy_mensal": round(float(dy_12m) / 12.0, 4) if dy_12m else 0.0,
            "patrimonio_liquido": float(patrimonio),
            "vacancia_fisica": float(vacancia),
            "dados_completos": bool(tem_preco and tem_fundamentos),
            "fonte_dados": fonte,
        }

        cnpj = i10.get("cnpj") or prev.get("cnpj")
        if cnpj:
            registro["cnpj"] = cnpj

        if proventos_12m:
            registro["proventos_12m"] = proventos_12m
            registro["ultimo_provento"] = i10.get("ultimo_provento") or prev.get("ultimo_provento") or proventos_12m[0]

        if symbol in checados_i10:
            registro[f"_chk_{FONTE_INVESTIDOR10}"] = hoje_str
        elif prev.get(f"_chk_{FONTE_INVESTIDOR10}"):
            registro[f"_chk_{FONTE_INVESTIDOR10}"] = prev[f"_chk_{FONTE_INVESTIDOR10}"]

        # Controle de cooldown para evitar martelar ativos inexistentes no Yahoo/Brapi
        if symbol in misses_yahoo:
            registro[f"_miss_{FONTE_YAHOO}"] = hoje_str
        elif not y and prev.get(f"_miss_{FONTE_YAHOO}"):
            registro[f"_miss_{FONTE_YAHOO}"] = prev[f"_miss_{FONTE_YAHOO}"]

        if symbol in misses_brapi:
            registro[f"_miss_{FONTE_BRAPI}"] = hoje_str
        elif not b and prev.get(f"_miss_{FONTE_BRAPI}"):
            registro[f"_miss_{FONTE_BRAPI}"] = prev[f"_miss_{FONTE_BRAPI}"]

        merged[symbol] = registro

    return merged


def main():
    tickers = read_tickers()
    print(f"📌 Lendo {len(tickers)} tickers únicos de {TICKERS_FILE}...")

    if not tickers:
        print("⚠️ Nenhum ticker encontrado. Encerrando.")
        return

    hoje_com_hora = datetime.now(timezone.utc)
    hoje = datetime(hoje_com_hora.year, hoje_com_hora.month, hoje_com_hora.day)
    hoje_str = hoje.strftime("%Y-%m-%d")

    estado_anterior = read_estado_anterior()
    print(f"📦 Estado anterior carregado: {len(estado_anterior)} tickers.")

    # Etapa 1: Fundamentus em lote (prioridade, 2 requisições no total)
    print("\n--- Etapa 1/4: preço e fundamentos via Fundamentus (fonte primária, 2 requisições) ---")
    fundamentus_data = fetch_fundamentus_all()

    falha_ampla_fundamentus = bool(
        tickers and (len([t for t in tickers if t not in fundamentus_data]) / len(tickers)) > LIMIAR_FALHA_AMPLA_PCT
    )
    if falha_ampla_fundamentus:
        print("  🚨 ALERTA: falha ampla detectada no Fundamentus (>50% ausentes). Protegendo cota da Brapi!")

    # Etapa 2: Investidor10 (janela inteligente + novos ativos / Fiagros)
    print("\n--- Etapa 2/4: Investidor10 (nome, segmento real, VPA, CNPJ, proventos, DY Fiagros) ---")
    inv10_data, checados_i10 = fetch_investidor10_all(tickers, estado_anterior, hoje)

    # Etapa 3: Yahoo Finance (.SA) — gratuito, só para quem ainda ficou sem preço hoje
    sem_preco_apos_1_2 = [
        t for t in tickers
        if not (fundamentus_data.get(t, {}).get("preco", 0.0) > 0)
        and not (inv10_data.get(t, {}).get("preco", 0.0) > 0)
    ]
    print(f"\n--- Etapa 3/4: Yahoo Finance (.SA) gratuito ({len(sem_preco_apos_1_2)} sem preço no Fundamentus/i10 hoje) ---")
    if falha_ampla_fundamentus:
        print("  ⏭️  Falha ampla no Fundamentus — pulando Yahoo em massa para preservar tempo; mantendo cache anterior.")
        yahoo_data, misses_yahoo = {}, set()
    else:
        yahoo_data, misses_yahoo = fetch_yahoo_fallback(sem_preco_apos_1_2, estado_anterior, hoje)

    # Etapa 4: Brapi como último recurso ultra-protegido (máx 15/dia + cooldown 14d)
    sem_preco_apos_3 = [
        t for t in sem_preco_apos_1_2
        if not (yahoo_data.get(t, {}).get("preco", 0.0) > 0)
        # Se o ativo já tem dado bom recente do Investidor10 (< 10 dias), não precisa gastar cota da Brapi!
        and not (
            estado_anterior.get(t, {}).get("preco", 0.0) > 0
            and FONTE_INVESTIDOR10 in (estado_anterior.get(t, {}).get("fonte_dados") or "")
        )
    ]
    print(f"\n--- Etapa 4/4: Brapi como último recurso ({len(sem_preco_apos_3)} candidatos restantes) ---")
    if not ENABLE_BRAPI:
        print("  🚫 ENABLE_BRAPI=false — pulando Brapi nesta execução.")
        brapi_data, misses_brapi = {}, set()
    elif falha_ampla_fundamentus:
        print("  🛡️ Falha ampla no Fundamentus — Brapi bloqueada nesta execução para proteger a cota gratuita.")
        brapi_data, misses_brapi = {}, set()
    else:
        if sem_preco_apos_3 and not BRAPI_TOKEN:
            print("  ⚠️ BRAPI_TOKEN não detectado — fallback pode vir limitado.")
        brapi_data, misses_brapi = fetch_brapi_fallback(sem_preco_apos_3, estado_anterior, hoje)

    fiis_data = merge_data(
        tickers=tickers,
        fundamentus_data=fundamentus_data,
        inv10_data=inv10_data,
        checados_i10=checados_i10,
        yahoo_data=yahoo_data,
        misses_yahoo=misses_yahoo,
        brapi_data=brapi_data,
        misses_brapi=misses_brapi,
        estado_anterior=estado_anterior,
        hoje_str=hoje_str,
    )

    completos = sum(1 for v in fiis_data.values() if v["dados_completos"])
    total_fiagros = sum(1 for v in fiis_data.values() if v.get("tipo_ativo") == "fiagro")
    total_fiis_puros = sum(1 for v in fiis_data.values() if v.get("tipo_ativo") == "fii")
    total_acoes = sum(1 for v in fiis_data.values() if v.get("tipo_ativo") == "acao")

    fontes_usadas = [FONTE_FUNDAMENTUS]
    if inv10_data:
        fontes_usadas.append(FONTE_INVESTIDOR10)
    if yahoo_data:
        fontes_usadas.append(FONTE_YAHOO)
    if brapi_data:
        fontes_usadas.append(FONTE_BRAPI)

    result = {
        "gerado_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "fonte": "+".join(fontes_usadas),
        "total_fiis": len(fiis_data),
        "total_fiagros": total_fiagros,
        "fiis_com_dados_completos": completos,
        "fiis": fiis_data,
    }

    # Compacto (separators=(",", ":")) economiza ~37% de banda e RAM no Android
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    print(
        f"\n🎉 SUCESSO! {len(fiis_data)} ativos salvos em {OUTPUT_FILE} "
        f"(FIIs={total_fiis_puros}, Fiagros={total_fiagros}, Ações={total_acoes} | "
        f"{completos} completos | i10={len(checados_i10)} | yahoo={len(yahoo_data)} | brapi={len(brapi_data)})."
    )


if __name__ == "__main__":
    main()
