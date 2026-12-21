import os
import re
import json
import time
import random
import html as html_lib
import http.cookiejar
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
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
YAHOO_SLEEP_MIN = float(os.environ.get("YAHOO_SLEEP_MIN", "0.45"))
YAHOO_SLEEP_MAX = float(os.environ.get("YAHOO_SLEEP_MAX", "0.90"))
YAHOO_BATCH_SIZE = int(os.environ.get("YAHOO_BATCH_SIZE", "50"))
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
# ETFs de acumulação (sem proventos) têm preço diário via Yahoo Finance (.SA) e
# só precisam de rechecagem de metadados no Investidor10 a cada 30 dias (~7 req/noite).
CHECAGEM_ETF_ACUM_DIAS = int(os.environ.get("CHECAGEM_ETF_ACUM_DIAS", "30"))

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

# Catálogo verificado de FI-Infras ativos na B3 (Lei 12.431/2011 - isentos de IR)
KNOWN_FI_INFRAS = {
    "AZIN11", "BCDI11", "BDIF11", "BDIV11", "BIDB11", "BINC11", "BISE11", "BODB11",
    "BODI11", "BRZP11", "CDII11", "COPN11", "CPDI11", "CPTI11", "DIVS11", "EGIS11",
    "ENDD11", "EXIF11", "IFRA11", "IFRI11", "INFB11", "IRIF11", "ISEN11", "ISET11",
    "ISNN11", "ISNT11", "ISTT11", "JMBI11", "JURO11", "KDIF11", "KNDI11", "KNOX11",
    "NUIF11", "OGIN11", "PFIN11", "PICE11", "PPEI11", "PREE11", "RBIF11", "RIFF11",
    "RZDL11", "SNID11", "SUIN11", "VIGT11", "VINF11", "XPID11", "XPIE11",
}

# Catálogo verificado de ETFs ativos na B3 (Renda Variável, Renda Fixa, Dividendos,
# Internacional, Ouro e Cripto). Proventos de ETFs pagadores sofrem IRRF de 15% na fonte
# (fiis.json mantém o valor bruto oficial da B3; o app aplica -15% IR automaticamente).
KNOWN_ETFS = {
    "03BK11", "3PRE11", "5PRE11", "ABTC11", "ACWI11", "AGGX11", "AGRI11", "ALUG11",
    "AMAB11", "AREA11", "ARGE11", "AUPO11", "AURO11", "AUVP11", "B3BR11", "B5MB11",
    "B5P211", "BBOI11", "BBOV11", "BBSD11", "BCIC11", "BDAP11", "BDEF11", "BDEV11",
    "BDOM11", "BEST11", "BIMA11", "BITC11", "BITH11", "BITI11", "BIZD11", "BLFT11",
    "BMMT11", "BNDX11", "BNKS11", "BOL511", "BOVA11", "BOVB11", "BOVS11", "BOVV11",
    "BOVX11", "BPRE11", "BRAX11", "BRAZ11", "BREW11", "BRIA11", "BRXC11", "BTER11",
    "BVBR11", "BXPO11", "BZEQ11", "CAPE11", "CASA11", "CDIB11", "CHIP11", "CMDB11",
    "COIN11", "CORN11", "CRPT11", "DEBB11", "DEBX11", "DEFI11", "DIGY11", "DINF11",
    "DIVD11", "DIVO11", "DOLA11", "DOLB11", "DOLX11", "DORO11", "DVER11", "EBIT11",
    "ECOO11", "ELAS11", "ESGB11", "ETHE11", "ETHY11", "EUAT11", "EWBZ11", "FBOV11",
    "FDIV11", "FIND11", "FIXA11", "FIXX11", "FMUN11", "FOMO11", "FSPY11", "GBIT11",
    "GBTC11", "GDIV11", "GENB11", "GICP11", "GLDI11", "GLDX11", "GLFT11", "GLMP11",
    "GOAT11", "GOLB11", "GOLD11", "GOLX11", "GOVE11", "GPCA11", "GPOS11", "GPRE11",
    "GPUS11", "GXUS11", "HASH11", "HERT11", "HGBR11", "HIGH11", "HODL11", "HTEK11",
    "HYBR11", "HYPH11", "HYPL11", "IB5M11", "IBOB11", "IDKA11", "IMAB11", "IMBB11",
    "IRFM11", "ISUS11", "IVVB11", "IVWO11", "IWMI11", "JOGO11", "LFIN11", "LFIX11",
    "LFTB11", "LFTI11", "LFTS11", "LFTX11", "LIQB11", "LLBR11", "LLFT11", "LTBX11",
    "LTMG11", "LTNB11", "LVOL11", "MARG11", "MATB11", "MILL11", "MUND11", "NASD11",
    "NB0211", "NB0511", "NB1011", "NBIT11", "NBOV11", "NCDI11", "NDIV11", "NLFA11",
    "NOVO11", "NSDV11", "NTB511", "NTNF11", "NTNS11", "NUCL11", "OBRA11", "OLEO11",
    "OROF11", "OURO11", "PACB11", "PACC11", "PACG11", "PACL11", "PEVC11", "PHIP11",
    "PIBB11", "PIPE11", "PKIN11", "PLUS11", "POSB11", "POWR11", "PRAF11", "PREX11",
    "PRNX11", "QBTC11", "QDFI11", "QETH11", "QLBR11", "QQQI11", "QQQQ11", "QSOL11",
    "RARA11", "REAL11", "REVE11", "RICO11", "RVDI11", "S1BK11", "SCVB11", "SELI11",
    "SFIX11", "SILK11", "SLVR11", "SMAB11", "SMAC11", "SMAL11", "SOLH11", "SPBZ11",
    "SPXB11", "SPXH11", "SPXI11", "SPXR11", "SPXU11", "SPYI11", "SPYR11", "SVAL11",
    "T10R11", "TD3511", "TD5011", "TD6011", "TECK11", "TECX11", "TOPY11", "TRIG11",
    "TUDO11", "USDB11", "USTK11", "UTEC11", "UTLI11", "UTLL11", "VTBR11", "VTUS11",
    "VWRA11", "WEB311", "WEJR11", "WRLD11", "XB3011", "XB3511", "XB4511", "XB5011",
    "XBB511", "XBCI11", "XBIB11", "XBIT11", "XBOV11", "XCAP11", "XDIV11", "XETH11",
    "XF3311", "XF3511", "XF3711", "XFIX11", "XINA11", "XRPH11", "XSPI11", "XVAL11",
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

# Formato de ticker B3: 4 alfanuméricos (ao menos 1 letra) + 1-2 dígitos + opcional 1 letra
# Aceita B3SA3, SPG211, G2DI33 e ETFs de tesouro iniciados com dígito (03BK11, 3PRE11, 5PRE11).
TICKER_RE = re.compile(r'^(?=[A-Z0-9]{4}\d)(?=.*[A-Z])[A-Z0-9]{4}\d{1,2}[A-Z]?$')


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


def _is_fiinfra_symbol(symbol, i10=None, prev=None):
    if symbol in KNOWN_FI_INFRAS:
        return True
    if i10:
        seg = (i10.get("segmento") or "").lower()
        if "infra" in seg:
            return True
    if prev:
        if (prev.get("tipo_ativo") or "").lower() in ("fi_infra", "fi-infra", "fiinfra"):
            return True
        if "fi-infra" in (prev.get("segmento") or "").lower():
            return True
    return False


def _is_etf_symbol(symbol, i10=None, prev=None):
    if symbol in KNOWN_ETFS:
        return True
    if i10 and i10.get("_is_etf"):
        return True
    if prev:
        if (prev.get("tipo_ativo") or "").lower() == "etf":
            return True
        if (prev.get("setor_atuacao") or "").strip().lower() == "etf":
            return True
    return False


def _detectar_tipo_ativo(symbol, i10=None, prev=None):
    if _is_etf_symbol(symbol, i10, prev):
        return "etf"
    if _is_fiinfra_symbol(symbol, i10, prev):
        return "fi_infra"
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
    if u in ("b", "bi") or u.startswith("bilh"):
        return base * 1_000_000_000
    if u in ("m", "mi") or u.startswith("milh"):
        return base * 1_000_000
    if u in ("k",) or u.startswith("mil"):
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
    if nome:
        nome = html_lib.unescape(nome).strip()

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


def _parse_investidor10_etf_html(html):
    text = html_lib.unescape(_get_flat_text(html))

    preco_txt = (
        _extract_after(text, r"Valor\s+atual", r"R\$\s*([\d\.,]+)", window=40)
        or _extract_after(text, r"Cota[çc][ãa]o", r"R\$\s*([\d\.,]+)", window=40)
    )

    m_cat = re.search(
        r"Categoria\s*:?\s*([A-Za-zÀ-ú0-9/ \-&]+?)\s+(?:Valor atual|Cota[çc][ãa]o|Varia[çc][ãa]o)",
        text,
        re.IGNORECASE,
    )
    segmento = m_cat.group(1).strip(" -:") if m_cat else None

    cap_match = re.search(
        r"Capitaliza[çc][ãa]o\s*R\$\s*([\d\.,]+)\s*(Bilh\w*|Milh\w*|Mil\b|Bi\b|Mi\b|[BMK]\b)?",
        text,
        re.IGNORECASE,
    )
    valor_mercado = 0.0
    if cap_match:
        valor_mercado = _to_float_br_com_unidade(cap_match.group(1), cap_match.group(2))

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
        h2_m = re.search(r"<h2[^>]*>(.*?)</h2>", html, re.DOTALL | re.IGNORECASE)
        if h2_m:
            nome = re.sub(r"<[^>]+>", "", h2_m.group(1)).strip()
    if nome:
        nome = html_lib.unescape(nome).strip()

    resultado = {"_is_etf": True}
    if nome:
        resultado["nome"] = nome
    if preco_txt:
        resultado["preco"] = _to_float_br(preco_txt)
    if segmento:
        resultado["segmento"] = segmento
    if valor_mercado:
        resultado["valor_mercado"] = valor_mercado

    proventos = _parse_investidor10_proventos(text)
    if proventos:
        resultado["proventos_12m"] = proventos
        resultado["ultimo_provento"] = proventos[0]

    # Só considera sucesso se encontrou ao menos preço, nome ou categoria válidos
    if len(resultado) <= 1:
        return {}
    return resultado


def fetch_investidor10_fii(ticker, session=None):
    # Roteamento direto por classe evita 404 desnecessário e reduz requisições no Investidor10
    if ticker in KNOWN_ETFS:
        urls = (("etf", f"https://investidor10.com.br/etfs/{ticker.lower()}/"),)
    elif ticker in KNOWN_FI_INFRAS or ticker in KNOWN_FIAGROS:
        urls = (("fii", f"https://investidor10.com.br/fiis/{ticker.lower()}/"),)
    elif ticker in STOCK_UNITS:
        urls = (("acao", f"https://investidor10.com.br/acoes/{ticker.lower()}/"),)
    elif not (ticker.endswith("11") or ticker.endswith("11B")):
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
        if kind == "etf":
            referer = "https://investidor10.com.br/etfs/"
        elif kind == "fii":
            referer = "https://investidor10.com.br/fiis/"
        else:
            referer = "https://investidor10.com.br/acoes/"
        try:
            html = _http_get(url, session=session, referer=referer)
        except BlockedError:
            raise
        except Exception as e:
            ultimo_erro = e
            continue

        resultado = _parse_investidor10_etf_html(html) if kind == "etf" else _parse_investidor10_html(html)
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


def fetch_investidor10_etfs_bulk(session=None, max_pages=10):
    """Coleta a tabela completa de ETFs em lote (/etfs/?page=1..N — ~4 requisições cobrem
    ~243 ETFs todos os dias com preço, nome, capitalização, DY e categoria), eliminando
    centenas de raspagens individuais de ETFs de acumulação."""
    if not ENABLE_INVESTIDOR10:
        return {}

    result = {}
    own_session = session is None
    if own_session:
        session = _new_session()
    try:
        for page in range(1, max_pages + 1):
            url = f"https://investidor10.com.br/etfs/?page={page}"
            try:
                html = _http_get(url, session=session, referer="https://investidor10.com.br/etfs/")
            except BlockedError as be:
                print(f"    🛡️ [i10-etfs-bulk] Bloqueio na página {page} ({be}) — seguindo com Yahoo em lote.")
                break
            except Exception as e:
                print(f"    ⚠️ [i10-etfs-bulk] Falha na página {page}: {e}")
                break

            rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL | re.IGNORECASE)
            added = 0
            for row in rows[1:]:
                cells = [
                    html_lib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip())
                    for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL | re.IGNORECASE)
                ]
                if len(cells) < 11:
                    continue
                m_tk = re.match(r"#\d+\s+([A-Z0-9]{4}\d{1,2}[A-Z]?)\s*(.*)", cells[0])
                if not m_tk:
                    continue
                tk = m_tk.group(1).upper()
                if not TICKER_RE.match(tk):
                    continue
                nome = m_tk.group(2).strip()
                preco_m = re.search(r"([\d\.,]+)", cells[1])
                preco = _to_float_br(preco_m.group(1)) if preco_m else 0.0
                cap_m = re.search(r"([\d\.,]+)\s*(Bilh\w*|Milh\w*|Mil\b|Bi\b|Mi\b|[BMK]\b)?", cells[4], re.IGNORECASE)
                valor_mercado = _to_float_br_com_unidade(cap_m.group(1), cap_m.group(2)) if cap_m else 0.0
                dy_m = re.search(r"([\d,]+)\s*%", cells[5])
                dy_pct = _to_float_br(dy_m.group(1)) if dy_m else 0.0
                cat = cells[10].strip(" -")

                entry = {"_is_etf": True}
                if nome:
                    entry["nome"] = nome
                if preco > 0:
                    entry["preco"] = preco
                if valor_mercado > 0:
                    entry["valor_mercado"] = valor_mercado
                if dy_pct > 0:
                    entry["dy_12m_pct"] = dy_pct
                if cat:
                    entry["segmento"] = cat
                result[tk] = entry
                added += 1

            # Investidor10 retorna até 80 ETFs por página; menos que 50 indica última página
            if added < 50:
                break
            _sleep_jitter(0.35, 0.70)
    finally:
        if own_session:
            _close_session(session)

    if result:
        print(f"  ✅ {len(result)} ETFs lidos em lote no Investidor10 (/etfs/, ~{(len(result) // 80) + 1} requisições).")
    return result


def precisa_checar_investidor10(ticker, estado_anterior, hoje, etf_bulk=None):
    prev = estado_anterior.get(ticker)
    bulk_entry = (etf_bulk or {}).get(ticker)

    # ETFs já atualizados hoje pela tabela em lote (/etfs/):
    # - Se for ETF de acumulação (sem proventos históricos e DY da tabela == 0%),
    #   ZERO requisição individual necessária (cotação, nome, PL e categoria já vieram no lote!).
    # - Se a tabela mostrar DY > 0% e ainda não tiver histórico de proventos, raspa individualmente!
    is_etf = (ticker in KNOWN_ETFS) or ((prev or {}).get("tipo_ativo") == "etf") or bool(bulk_entry)
    if is_etf and bulk_entry:
        bulk_dy = float(bulk_entry.get("dy_12m_pct") or 0.0)
        has_provs = bool((prev or {}).get("proventos_12m"))
        if not has_provs:
            return bulk_dy > 0.0

    if not prev:
        return True  # ativo novo (ex: Fiagros, FI-Infras, ETFs fora da tabela) — semeia imediatamente

    # Se é Fiagro conhecido e ainda não tem CNPJ (para FNET) ou tipo_ativo, semeia agora
    if ticker in KNOWN_FIAGROS and (not prev.get("cnpj") or not prev.get("tipo_ativo")):
        return True

    # Se é FI-Infra conhecido e ainda não foi tipado/semeado, semeia agora
    if ticker in KNOWN_FI_INFRAS and (prev.get("tipo_ativo") != "fi_infra" or not prev.get("nome") or prev.get("nome") == ticker):
        return True

    # Se é ETF conhecido e ainda não foi tipado/semeado, semeia agora
    if ticker in KNOWN_ETFS and prev.get("tipo_ativo") != "etf":
        return True

    ultima_checagem_str = prev.get(f"_chk_{FONTE_INVESTIDOR10}")
    if not ultima_checagem_str:
        return True

    dias = _dias_desde(ultima_checagem_str, hoje)
    if dias is None:
        return True
    if dias <= 0:
        return False  # já checado hoje — evita raspagem duplicada na checagem das 04h ou re-execução

    # Fallback para ETFs de acumulação se o lote /etfs/ não os retornou: rechecagem suave a cada 30 dias
    is_etf_acum = is_etf and not prev.get("proventos_12m")
    if is_etf_acum:
        return dias >= CHECAGEM_ETF_ACUM_DIAS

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

    session = _new_session()
    try:
        # 2a. Tabela em lote de ETFs (~4 reqs cobrem ~243 ETFs com preço, nome, PL, DY e categoria todo dia)
        etf_bulk = fetch_investidor10_etfs_bulk(session=session)

        # 2b. Checagem individual somente para ativos na janela de proventos / segurança
        selecionados = [t for t in tickers if precisa_checar_investidor10(t, estado_anterior, hoje, etf_bulk=etf_bulk)]
        print(f"  🔎 {len(selecionados)} de {len(tickers)} tickers estão na janela individual hoje...")

        tickers_set = set(tickers)
        result = {t: dict(v) for t, v in etf_bulk.items() if t in tickers_set}
        # Só marca `_chk_i7` para ETFs de acumulação (sem proventos) vindos do lote;
        # ETFs pagadores mantêm o `_chk_i7` da última checagem individual de proventos!
        checados = {
            t for t, v in result.items()
            if not (estado_anterior.get(t) or {}).get("proventos_12m")
            and float(v.get("dy_12m_pct") or 0.0) <= 0.0
        }
        ok = 0
        consecutive_blocks = 0

        for idx, t in enumerate(selecionados, 1):
            try:
                dados = fetch_investidor10_fii(t, session=session)
                consecutive_blocks = 0
                checados.add(t)
                if dados:
                    if t in result:
                        merged_i10 = dict(result[t])
                        merged_i10.update(dados)
                        result[t] = merged_i10
                    else:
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

    print(f"  ✅ {len(result)} ativos atualizados via Investidor10 (lote ETFs={len(etf_bulk)}, individuais={ok}/{len(selecionados)}).")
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


def _yahoo_batch_fetch(tickers, session=None):
    """Consulta até 50 ativos por requisição via /v7/finance/quote (com cookie A3 + crumb).
    Reduz ~280 chamadas diárias para apenas 2–6 requisições HTTP, praticamente zerando o risco
    de rate-limit 429 em IPs de datacenter (GitHub Actions)."""
    if not tickers:
        return {}, False

    yahoo_data = {}
    try:
        if HAS_CURL_CFFI:
            sess = session if session is not None else _new_session()
            try:
                try:
                    sess.get("https://fc.yahoo.com", headers=CFFI_HTML_HEADERS, timeout=10)
                except Exception:
                    pass
                crumb = ""
                host_ok = YAHOO_HOSTS[0]
                for host in YAHOO_HOSTS:
                    r_cr = sess.get(f"{host}/v1/test/getcrumb", headers=CFFI_JSON_HEADERS, timeout=10)
                    if getattr(r_cr, "status_code", 0) == 200:
                        cand = (r_cr.text or "").strip()
                        if cand and "{" not in cand and "Too Many" not in cand:
                            crumb = cand
                            host_ok = host
                            break
                if not crumb:
                    return {}, False

                reqs = 0
                for i in range(0, len(tickers), YAHOO_BATCH_SIZE):
                    chunk = tickers[i:i + YAHOO_BATCH_SIZE]
                    syms = ",".join(f"{t}.SA" for t in chunk)
                    url = (
                        f"{host_ok}/v7/finance/quote"
                        f"?symbols={urllib.parse.quote(syms)}&crumb={urllib.parse.quote(crumb)}"
                    )
                    resp = sess.get(url, headers=CFFI_JSON_HEADERS, timeout=SCRAPE_TIMEOUT)
                    reqs += 1
                    status = getattr(resp, "status_code", 200)
                    if status in (401, 403, 429, 503):
                        print(f"    🛡️ [yahoo-batch] HTTP {status} no lote {reqs} — alternando para fallback individual.")
                        return yahoo_data, False
                    if status >= 400:
                        continue
                    data = resp.json()
                    for item in (data.get("quoteResponse") or {}).get("result") or []:
                        sym = (item.get("symbol") or "").upper().replace(".SA", "")
                        price = float(item.get("regularMarketPrice") or 0.0)
                        if sym and price > 0.0:
                            nome = (item.get("longName") or item.get("shortName") or "").strip()
                            yahoo_data[sym] = {"preco": round(price, 4), "nome": nome}
                    if i + YAHOO_BATCH_SIZE < len(tickers):
                        _sleep_jitter(0.35, 0.70)
                print(f"  ⚡ Yahoo Finance em lote: {len(yahoo_data)}/{len(tickers)} resolvidos em apenas {reqs} requisições!")
                return yahoo_data, True
            finally:
                if session is None:
                    _close_session(sess)
        else:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            opener.addheaders = [
                ("User-Agent", HEADERS["User-Agent"]),
                ("Accept", "application/json,text/html,*/*"),
                ("Accept-Language", "pt-BR,pt;q=0.9,en-US;q=0.8"),
            ]
            try:
                opener.open("https://fc.yahoo.com", timeout=10)
            except Exception:
                pass
            crumb = ""
            host_ok = YAHOO_HOSTS[0]
            for host in YAHOO_HOSTS:
                try:
                    cand = opener.open(f"{host}/v1/test/getcrumb", timeout=10).read().decode("utf-8", errors="ignore").strip()
                    if cand and "{" not in cand and "Too Many" not in cand:
                        crumb = cand
                        host_ok = host
                        break
                except Exception:
                    continue
            if not crumb:
                return {}, False

            reqs = 0
            for i in range(0, len(tickers), YAHOO_BATCH_SIZE):
                chunk = tickers[i:i + YAHOO_BATCH_SIZE]
                syms = ",".join(f"{t}.SA" for t in chunk)
                url = (
                    f"{host_ok}/v7/finance/quote"
                    f"?symbols={urllib.parse.quote(syms)}&crumb={urllib.parse.quote(crumb)}"
                )
                try:
                    raw = opener.open(url, timeout=SCRAPE_TIMEOUT).read().decode("utf-8", errors="ignore")
                except urllib.error.HTTPError as he:
                    if he.code in (401, 403, 429, 503):
                        print(f"    🛡️ [yahoo-batch] HTTP {he.code} no lote {reqs + 1} — alternando para fallback individual.")
                        return yahoo_data, False
                    continue
                reqs += 1
                data = json.loads(raw)
                for item in (data.get("quoteResponse") or {}).get("result") or []:
                    sym = (item.get("symbol") or "").upper().replace(".SA", "")
                    price = float(item.get("regularMarketPrice") or 0.0)
                    if sym and price > 0.0:
                        nome = (item.get("longName") or item.get("shortName") or "").strip()
                        yahoo_data[sym] = {"preco": round(price, 4), "nome": nome}
                if i + YAHOO_BATCH_SIZE < len(tickers):
                    _sleep_jitter(0.35, 0.70)
            print(f"  ⚡ Yahoo Finance em lote: {len(yahoo_data)}/{len(tickers)} resolvidos em apenas {reqs} requisições!")
            return yahoo_data, True
    except Exception as e:
        print(f"    ⚠️ [yahoo-batch] Indisponível ({e}) — alternando para fallback individual.")
        return yahoo_data, False


def fetch_yahoo_fallback(tickers, estado_anterior, hoje):
    if not ENABLE_YAHOO or not tickers:
        return {}, set(), False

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
        return {}, set(), False

    yahoo_data = {}
    misses = set()
    preferred_host_idx = 0
    consecutive_blocks = 0
    circuit_open = False
    session = _new_session()
    try:
        # 1º: Modo Lote (/v7/finance/quote, 50 tickers/req -> 2 a 6 requisições no total!)
        batch_data, batch_complete = _yahoo_batch_fetch(elegiveis, session=session)
        yahoo_data.update(batch_data)

        restantes = [t for t in elegiveis if t not in yahoo_data]
        # Se o lote respondeu integralmente com sucesso, os poucos ausentes não existem no Yahoo
        # (evita disparar chamadas individuais desnecessárias em 404 conhecidos).
        if batch_complete and len(batch_data) > 0:
            # Faz uma checagem individual apenas se sobrarem <= 15 tickers (confirmação cirúrgica)
            if len(restantes) > 15:
                misses.update(restantes)
                restantes = []

        # 2º: Fallback individual (/v8/finance/chart) somente para o que o lote não trouxe
        for t in restantes:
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
                    circuit_open = True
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
    return yahoo_data, misses, circuit_open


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


def _calcular_dy_por_proventos_12m(proventos_12m, preco, hoje):
    """Calcula DY 12M exato somando apenas proventos com data_com nos últimos 365 dias
    (máximo 12 meses), evitando inflar DY de ETFs trimestrais/semestrais."""
    if not proventos_12m or not preco or preco <= 0:
        return 0.0
    cutoff = hoje - timedelta(days=366)
    soma = 0.0
    usados = 0
    for p in proventos_12m:
        dcom_str = p.get("data_com") or ""
        try:
            dcom = datetime.strptime(dcom_str, "%Y-%m-%d")
        except ValueError:
            continue
        if dcom < cutoff:
            continue
        val = float(p.get("valor_por_cota") or 0.0)
        if val > 0:
            soma += val
            usados += 1
            if usados >= 12:
                break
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
    hoje=None,
):
    if hoje is None:
        hoje = datetime.strptime(hoje_str, "%Y-%m-%d")
    merged = {}

    for symbol in tickers:
        f = fundamentus_data.get(symbol, {})
        i10 = inv10_data.get(symbol, {})
        y = yahoo_data.get(symbol, {})
        b = brapi_data.get(symbol, {})
        prev = estado_anterior.get(symbol, {})

        tipo_ativo = _detectar_tipo_ativo(symbol, i10, prev)
        is_fiagro = tipo_ativo == "fiagro"
        is_fi_infra = tipo_ativo == "fi_infra"
        is_etf = tipo_ativo == "etf"

        preco = _first_positive(
            f.get("preco"),
            y.get("preco"),
            b.get("preco"),
            i10.get("preco"),
            prev.get("preco"),
        )
        nome = i10.get("nome") or b.get("nome") or y.get("nome") or prev.get("nome") or symbol

        if is_etf:
            p_vp = 0.0
            p_l = 0.0
            vacancia = 0.0
        else:
            p_vp = _first_positive(f.get("p_vp"), i10.get("p_vp"), prev.get("p_vp"))
            p_l = _first_not_none(f.get("p_l"), i10.get("p_l"), prev.get("p_l")) or 0.0
            vacancia = _first_not_none(f.get("vacancia_pct"), i10.get("vacancia_pct"), prev.get("vacancia_fisica")) or 0.0

        patrimonio = _first_positive(
            f.get("valor_mercado"),
            i10.get("valor_mercado"),
            prev.get("patrimonio_liquido"),
        )

        proventos_12m = i10.get("proventos_12m") or prev.get("proventos_12m")

        # Cálculo seguro de DY 12M por classe de ativo
        if is_etf:
            # ETFs: DY 12M bruto oficial calculado pelos proventos reais dos últimos 12 meses
            # (ou DY da tabela /etfs/ se houver proventos recém-anunciados). Acumulação = 0.0%.
            if proventos_12m:
                dy_12m = _calcular_dy_por_proventos_12m(proventos_12m, preco, hoje)
            else:
                dy_12m = float(i10.get("dy_12m_pct") or 0.0)
        elif is_fiagro or is_fi_infra:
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
        elif is_fi_infra:
            segmento = "FI-Infra"
            setor_atuacao = "Infraestrutura"
        elif is_etf:
            segmento = (i10.get("segmento") or prev.get("segmento") or "ETF").strip()
            setor_atuacao = "ETF"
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
        if is_etf:
            vpa = 0.0
        else:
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

        # Nos FI-Infras (ausentes do Fundamentus), recalcula P/VP diariamente usando
        # preço fresco do Yahoo Finance dividido pelo VPA em cache — 100% em tempo real!
        if is_fi_infra and not f.get("p_vp") and not i10.get("p_vp") and preco > 0 and vpa > 0:
            p_vp = round(preco / vpa, 4)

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

    tickers_fundamentus_esperados = [
        t for t in tickers if t not in KNOWN_FI_INFRAS and t not in KNOWN_ETFS
    ]
    falha_ampla_fundamentus = bool(
        tickers_fundamentus_esperados
        and (
            len([t for t in tickers_fundamentus_esperados if t not in fundamentus_data])
            / len(tickers_fundamentus_esperados)
        ) > LIMIAR_FALHA_AMPLA_PCT
    )
    if falha_ampla_fundamentus:
        print("  🚨 ALERTA: falha ampla detectada no Fundamentus (>50% ausentes). Protegendo cota da Brapi!")

    # Etapa 2: Investidor10 (janela inteligente + novos ativos / Fiagros / FI-Infras / ETFs)
    print("\n--- Etapa 2/4: Investidor10 (nome, segmento, VPA, CNPJ, proventos, FI-Infras e ETFs) ---")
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
        yahoo_data, misses_yahoo, yahoo_circuit_open = {}, set(), False
    else:
        yahoo_data, misses_yahoo, yahoo_circuit_open = fetch_yahoo_fallback(sem_preco_apos_1_2, estado_anterior, hoje)

    # Etapa 4: Brapi como último recurso ultra-protegido (máx 15/dia + cooldown 14d)
    sem_preco_apos_3 = [
        t for t in sem_preco_apos_1_2
        if not (yahoo_data.get(t, {}).get("preco", 0.0) > 0)
        # Se o ativo já tem dado bom em cache do Investidor10 ou Yahoo, não queima cota da Brapi!
        and not (
            estado_anterior.get(t, {}).get("preco", 0.0) > 0
            and (
                FONTE_INVESTIDOR10 in (estado_anterior.get(t, {}).get("fonte_dados") or "")
                or FONTE_YAHOO in (estado_anterior.get(t, {}).get("fonte_dados") or "")
            )
        )
    ]
    print(f"\n--- Etapa 4/4: Brapi como último recurso ({len(sem_preco_apos_3)} candidatos restantes) ---")
    if not ENABLE_BRAPI:
        print("  🚫 ENABLE_BRAPI=false — pulando Brapi nesta execução.")
        brapi_data, misses_brapi = {}, set()
    elif falha_ampla_fundamentus or yahoo_circuit_open:
        print("  🛡️ Disjuntor ativo (Fundamentus/Yahoo) — Brapi bloqueada nesta execução para proteger a cota gratuita.")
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
        hoje=hoje,
    )

    completos = sum(1 for v in fiis_data.values() if v["dados_completos"])
    total_fiagros = sum(1 for v in fiis_data.values() if v.get("tipo_ativo") == "fiagro")
    total_fi_infras = sum(1 for v in fiis_data.values() if v.get("tipo_ativo") == "fi_infra")
    total_etfs = sum(1 for v in fiis_data.values() if v.get("tipo_ativo") == "etf")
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
        "total_fi_infras": total_fi_infras,
        "total_etfs": total_etfs,
        "fiis_com_dados_completos": completos,
        "fiis": fiis_data,
    }

    # Compacto (separators=(",", ":")) economiza ~37% de banda e RAM no Android
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    print(
        f"\n🎉 SUCESSO! {len(fiis_data)} ativos salvos em {OUTPUT_FILE} "
        f"(FIIs={total_fiis_puros}, Fiagros={total_fiagros}, FI-Infras={total_fi_infras}, "
        f"ETFs={total_etfs}, Ações={total_acoes} | "
        f"{completos} completos | i10={len(checados_i10)} | yahoo={len(yahoo_data)} | brapi={len(brapi_data)})."
    )


if __name__ == "__main__":
    main()
