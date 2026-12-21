import os
import re
import json
import time
import random
import hashlib
import urllib.request
import urllib.error
from datetime import datetime, timezone

try:
    from curl_cffi import requests as cffi_requests
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False

TICKERS_FILE = "tickers.txt"
FIIS_JSON_FILE = "fiis.json"
OUTPUT_FILE = "comunicados.json"

REQUEST_TIMEOUT = 15
FE_SLEEP_MIN = float(os.environ.get("FE_SLEEP_MIN", "0.45"))
FE_SLEEP_MAX = float(os.environ.get("FE_SLEEP_MAX", "0.85"))
FNET_SLEEP_MIN = float(os.environ.get("FNET_SLEEP_MIN", "0.15"))
FNET_SLEEP_MAX = float(os.environ.get("FNET_SLEEP_MAX", "0.30"))
MAX_CONSECUTIVE_BLOCKS = int(os.environ.get("MAX_CONSECUTIVE_BLOCKS", "5"))

# Units de ações terminadas em 11 (não possuem comunicados de fundos)
STOCK_UNITS = {
    "TAEE11", "SANB11", "KLBN11", "BPAC11", "SAPR11", "ALUP11", "ENGI11",
    "TRPL11", "CPLE11", "SULA11", "ELET11", "AESB11", "RPMG11", "PPLA11",
    "GETT11", "BRBI11", "BRGE11", "MODL11", "RNEW11", "TIET11", "BIDI11",
    "IGTI11", "BFRE11", "PTCA11",
}

# ETFs listados na B3 (não pertencem ao fluxo de comunicados FII/Fiagro/FI-Infra)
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

# Cabeçalhos mínimos para curl_cffi (preserva UA/Sec-CH-UA nativos do perfil Chrome impersonado)
CFFI_HTML_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

CFFI_FNET_HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": "https://fnet.bmfbovespa.com.br/fnet/publico/abrirGerenciadorDocumentosCVM",
}

# Fallback para urllib puro quando curl_cffi não estiver instalado
URLLIB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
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


def _deterministic_hash(value, length=10):
    return hashlib.md5(value.encode("utf-8")).hexdigest()[:length]


def load_etf_tickers_from_fiis_json():
    """Lê tickers marcados como tipo_ativo == 'etf' no fiis.json para blindagem futura."""
    if not os.path.exists(FIIS_JSON_FILE):
        return set()
    try:
        with open(FIIS_JSON_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        fiis = data.get("fiis", {})
        return {
            t.upper()
            for t, v in fiis.items()
            if str(v.get("tipo_ativo") or "").strip().lower() == "etf"
        }
    except Exception:
        return set()


def read_fund_tickers(extra_skip=None):
    """Lê apenas tickers de fundos (FIIs, Fiagros e FI-Infras — terminados em 11/11B fora de
    STOCK_UNITS e KNOWN_ETFS). Evita requisições 404 desnecessárias de ações e ETFs."""
    if not os.path.exists(TICKERS_FILE):
        print(f"⚠️ Arquivo {TICKERS_FILE} não encontrado.")
        return []
    skip_set = STOCK_UNITS | KNOWN_ETFS | (extra_skip or set())
    with open(TICKERS_FILE, "r", encoding="utf-8") as f:
        tickers = []
        seen = set()
        for line in f:
            t = line.strip().upper()
            if not t or t.startswith("#") or t in seen:
                continue
            if t in skip_set:
                continue
            if not (t.endswith("11") or t.endswith("11B")):
                continue
            seen.add(t)
            tickers.append(t)
        return tickers


def load_cnpj_map():
    """Carrega {ticker: cnpj_14_digitos} do fiis.json para consulta direta à API oficial
    do FNET/B3 (CVM) — prioridade para todos os fundos com CNPJ (Fiagros e FIIs)."""
    if not os.path.exists(FIIS_JSON_FILE):
        return {}
    try:
        with open(FIIS_JSON_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        fiis = data.get("fiis", {})
        return {
            t.upper(): re.sub(r"\D", "", str(v.get("cnpj", "")))
            for t, v in fiis.items()
            if v.get("cnpj") and len(re.sub(r"\D", "", str(v.get("cnpj", "")))) == 14
        }
    except Exception as e:
        print(f"⚠️ Erro ao ler CNPJs de {FIIS_JSON_FILE}: {e}")
        return {}


def load_previous_comunicados():
    """Carrega comunicados.json anterior agrupado por ticker para preservar dados
    caso ocorra instabilidade ou bloqueio temporário durante a execução."""
    if not os.path.exists(OUTPUT_FILE):
        return {}
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        grouped = {}
        for item in data.get("comunicados") or []:
            t = str(item.get("ticker") or "").upper().strip()
            if t:
                grouped.setdefault(t, []).append(item)
        return grouped
    except Exception as e:
        print(f"⚠️ Não foi possível ler cache anterior de {OUTPUT_FILE}: {e}")
        return {}


def fetch_fnet_docs_by_cnpj(ticker, cnpj, session=None, limit=8, retries=2):
    """Consulta a API pública oficial do FNET/B3 (CVM) pelo CNPJ do fundo.
    Fonte estruturada oficial (JSON), livre de HTML scraping e bloqueios WAF."""
    if not cnpj or len(cnpj) != 14:
        return []

    url = (
        "https://fnet.bmfbovespa.com.br/fnet/publico/pesquisarGerenciadorDocumentosDados"
        f"?d=0&s=0&l={limit}&o%5B0%5D%5BdataEntrega%5D=desc&cnpjFundo={cnpj}"
    )

    payload = None
    for attempt in range(retries):
        try:
            if HAS_CURL_CFFI:
                if session is not None:
                    resp = session.get(url, headers=CFFI_FNET_HEADERS, timeout=REQUEST_TIMEOUT)
                else:
                    resp = cffi_requests.get(
                        url, headers=CFFI_FNET_HEADERS, timeout=REQUEST_TIMEOUT, impersonate="chrome"
                    )
                if getattr(resp, "status_code", 200) >= 400:
                    raise urllib.error.HTTPError(url, resp.status_code, f"HTTP {resp.status_code}", {}, None)
                payload = resp.json()
            else:
                req_headers = {**URLLIB_HEADERS, **CFFI_FNET_HEADERS}
                req = urllib.request.Request(url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
                    payload = json.loads(response.read().decode("utf-8", errors="ignore"))
            break
        except Exception as e:
            if attempt + 1 < retries:
                time.sleep(1.5)
                continue
            print(f"    ⚠️ [FNET] Falha ao buscar docs de {ticker} (CNPJ {cnpj}): {e}")
            return []

    docs = []
    seen_ids = set()
    for item in (payload or {}).get("data") or []:
        doc_id = str(item.get("id") or "").strip()
        if not doc_id or doc_id in seen_ids:
            continue
        seen_ids.add(doc_id)

        categoria = (item.get("categoriaDocumento") or "").strip()
        tipo_doc = (item.get("tipoDocumento") or "").strip()
        especie = (item.get("especieDocumento") or "").strip()
        data_ref = (item.get("dataReferencia") or "").strip()
        data_entrega_raw = (item.get("dataEntrega") or "").strip()

        # Converte '16/12/2026 14:58' -> '16.12.2026' (mesmo padrão dos PDFs)
        data_br = data_entrega_raw.split(" ")[0].replace("/", ".") if data_entrega_raw else ""

        tipo_limpo = categoria.split(" - ")[0].strip() if categoria else (tipo_doc or "Comunicado")
        partes_titulo = [p for p in [tipo_limpo, tipo_doc, especie] if p]
        partes_unicas = list(dict.fromkeys(partes_titulo))
        titulo = ", ".join(partes_unicas)
        if data_ref:
            ref_parts = data_ref.split("/")
            ref_short = f"{ref_parts[1]}/{ref_parts[2]}" if len(ref_parts) == 3 else data_ref
            titulo = f"{titulo} - {ref_short}"

        url_original = f"https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id={doc_id}&cvm=true"
        docs.append({
            "id": f"c_{ticker}_{doc_id}",
            "ticker": ticker,
            "tipo": tipo_limpo,
            "titulo": titulo or tipo_limpo,
            "data": data_br,
            "urlOriginal": url_original,
            "resumoIa": None,
        })

    return docs


def _fetch_fundsexplorer_html(url, session=None, retries=2):
    hdrs_cffi = {**CFFI_HTML_HEADERS, "Referer": "https://www.fundsexplorer.com.br/funds/"}
    hdrs_urllib = {**URLLIB_HEADERS, "Referer": "https://www.fundsexplorer.com.br/funds/"}

    for attempt in range(retries + 1):
        try:
            if HAS_CURL_CFFI:
                if session is not None:
                    resp = session.get(url, headers=hdrs_cffi, timeout=REQUEST_TIMEOUT)
                else:
                    resp = cffi_requests.get(
                        url, headers=hdrs_cffi, timeout=REQUEST_TIMEOUT, impersonate="chrome"
                    )
                status = getattr(resp, "status_code", 200)
                if status in (403, 429, 503):
                    if attempt < retries:
                        time.sleep(2.0 * (attempt + 1))
                        continue
                    raise BlockedError(f"FundsExplorer HTTP {status}", status_code=status)
                if status in (404, 410, 500):
                    return None
                if status >= 400:
                    return None
                html = resp.text
                if _is_soft_block_html(html, status):
                    raise BlockedError("Desafio WAF/Cloudflare no FundsExplorer", status_code=status)
                return html
            else:
                req = urllib.request.Request(url, headers=hdrs_urllib)
                with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
                    html = response.read().decode("utf-8", errors="ignore")
                    if _is_soft_block_html(html, 200):
                        raise BlockedError("Desafio WAF/Cloudflare no FundsExplorer", status_code=200)
                    return html
        except BlockedError:
            raise
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 503):
                if attempt < retries:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise BlockedError(f"FundsExplorer HTTP {e.code}", status_code=e.code)
            if e.code in (404, 410, 500):
                return None
        except Exception:
            if attempt < retries:
                time.sleep(1.2)
                continue
            return None
    return None


def _parse_fundsexplorer_comunicados(ticker, url, html, include_docs=True):
    comunicados = []
    seen_keys = set()
    docs_count = 0

    if not html or 'id="comunicados"' not in html:
        return comunicados, docs_count

    section = html.split('id="comunicados"')[1][:30000]

    # 1. Documentos PDF (somente quando ainda não vieram da API oficial FNET/B3)
    if include_docs:
        regex_doc = re.compile(r'<a href="([^"]+)"[^>]*>([^<]+)</a>\s*<p>([^<]+)</p>')
        for match in regex_doc.findall(section):
            if docs_count >= 8:
                break
            url_original = match[0].replace("&amp;", "&").strip()
            titulo = match[1].strip()
            data = match[2].strip()

            key = (ticker, url_original)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            id_doc = ""
            if "id=" in url_original:
                id_doc = url_original.split("id=")[1].split("&")[0].strip()
            if not id_doc:
                # Hash MD5 determinístico (corrige instabilidade do hash() do Python 3)
                id_doc = _deterministic_hash(url_original, length=10)

            tipo = titulo.split(",")[0].strip() if "," in titulo else "Comunicado"

            comunicados.append({
                "id": f"c_{ticker}_{id_doc}",
                "ticker": ticker,
                "tipo": tipo,
                "titulo": titulo,
                "data": data,
                "urlOriginal": url_original,
                "resumoIa": None,
            })
            docs_count += 1

    # 2. Rendimento mais recente (Aviso aos Cotistas) com ID único por data base!
    regex_rend = re.compile(
        r'<div class="communicated__grid__row communicated__grid__rend">.*?'
        r"Rendimento no valor de (.*?) por cota no dia (.*?)</p>.*?"
        r"<li><b>(.*?)</b> Data base",
        re.DOTALL,
    )
    matches_rend = regex_rend.findall(section)
    if matches_rend:
        match = matches_rend[0]
        valor = match[0].strip()
        data_pagamento = match[1].strip()
        data_base = match[2].strip()

        titulo = f"Rendimento: {valor} (Pag: {data_pagamento})"
        rend_url = f"{url}#comunicados"

        data_slug = re.sub(r"\D", "", data_base)
        if not data_slug:
            data_slug = _deterministic_hash(f"{valor}|{data_pagamento}", length=8)

        key = (ticker, rend_url, titulo)
        if key not in seen_keys:
            seen_keys.add(key)
            comunicados.append({
                "id": f"c_{ticker}_rend_{data_slug}",
                "ticker": ticker,
                "tipo": "Aviso aos Cotistas",
                "titulo": titulo,
                "data": data_base,
                "urlOriginal": rend_url,
                "resumoIa": None,
            })

    return comunicados, docs_count


def fetch_comunicados_for_ticker(
    ticker,
    cnpj="",
    fnet_session=None,
    fe_session=None,
    fe_enabled=True,
):
    """Obtém comunicados de um fundo priorizando a API pública oficial FNET/B3 (CVM)
    sempre que houver CNPJ, e complementando com o FundsExplorer (com disjuntor)."""
    comunicados = []
    seen_urls = set()
    fnet_docs_count = 0

    # 1. Prioridade oficial: API pública FNET/B3 (CVM) quando o fundo já possui CNPJ
    if cnpj:
        fnet_docs = fetch_fnet_docs_by_cnpj(ticker, cnpj, session=fnet_session, limit=8)
        for d in fnet_docs:
            u = d.get("urlOriginal", "")
            if u not in seen_urls:
                seen_urls.add(u)
                comunicados.append(d)
                fnet_docs_count += 1
        _sleep_jitter(FNET_SLEEP_MIN, FNET_SLEEP_MAX)

    # 2. FundsExplorer: traz aviso de rendimento (para todos) e PDFs (para fundos ainda sem CNPJ/FNET)
    fe_blocked = False
    if fe_enabled:
        url = f"https://www.fundsexplorer.com.br/funds/{ticker.lower()}"
        try:
            html = _fetch_fundsexplorer_html(url, session=fe_session)
            fe_items, _ = _parse_fundsexplorer_comunicados(
                ticker, url, html, include_docs=(fnet_docs_count == 0)
            )
            for item in fe_items:
                u = item.get("urlOriginal", "")
                if u not in seen_urls:
                    seen_urls.add(u)
                    comunicados.append(item)
        except BlockedError:
            fe_blocked = True

    return ticker, comunicados, fe_blocked


def main():
    etf_from_json = load_etf_tickers_from_fiis_json()
    tickers = read_fund_tickers(extra_skip=etf_from_json)
    if not tickers:
        print("⚠️ Nenhum ticker de fundo encontrado em tickers.txt")
        return

    cnpj_map = load_cnpj_map()
    previous_by_ticker = load_previous_comunicados()
    prev_total = sum(len(v) for v in previous_by_ticker.values())

    print(
        f"📌 Processando {len(tickers)} fundos (FIIs + Fiagros + FI-Infras; ações e ETFs ignorados) "
        f"| {len(cnpj_map)} CNPJs para API oficial FNET/B3 "
        f"| cache anterior: {prev_total} comunicados "
        f"| curl_cffi={'ON' if HAS_CURL_CFFI else 'OFF'}..."
    )

    all_comunicados = []
    total = len(tickers)
    fe_consecutive_blocks = 0
    fe_circuit_open = False
    preserved_from_cache = 0

    fnet_session = _new_session()
    fe_session = _new_session()
    try:
        for i, ticker in enumerate(tickers, start=1):
            cnpj = cnpj_map.get(ticker, "")
            _, comunicados, fe_blocked = fetch_comunicados_for_ticker(
                ticker,
                cnpj=cnpj,
                fnet_session=fnet_session,
                fe_session=fe_session,
                fe_enabled=(not fe_circuit_open),
            )

            if fe_blocked:
                fe_consecutive_blocks += 1
                print(
                    f"  🛡️ [{i}/{total}] {ticker}: bloqueio/rate-limit no FundsExplorer "
                    f"[{fe_consecutive_blocks}/{MAX_CONSECUTIVE_BLOCKS}]",
                    flush=True,
                )
                if fe_consecutive_blocks >= MAX_CONSECUTIVE_BLOCKS:
                    fe_circuit_open = True
                    print(
                        "  🚨 Disjuntor FundsExplorer acionado — seguindo somente com API oficial "
                        "FNET/B3 + preservação de cache anterior.",
                        flush=True,
                    )
                else:
                    time.sleep(3.0 if fe_consecutive_blocks <= 2 else 8.0)
            else:
                if not fe_circuit_open:
                    fe_consecutive_blocks = 0

            if comunicados:
                all_comunicados.extend(comunicados)
                if i % 25 == 0 or i == total or cnpj:
                    print(f"🚀 [{i}/{total}] {ticker}: {len(comunicados)} comunicados obtidos", flush=True)
            elif ticker in previous_by_ticker:
                # Preserva os comunicados anteriores se houve falha temporária/disjuntor neste fundo
                cached = previous_by_ticker[ticker]
                all_comunicados.extend(cached)
                preserved_from_cache += 1
                if i % 25 == 0 or fe_blocked:
                    print(f"  📦 [{i}/{total}] {ticker}: {len(cached)} comunicados preservados do cache", flush=True)

            if not fe_circuit_open:
                _sleep_jitter(FE_SLEEP_MIN, FE_SLEEP_MAX)
    finally:
        _close_session(fnet_session)
        _close_session(fe_session)

    # Trava de segurança: nunca sobrescreve com arquivo vazio se havia cache saudável
    if prev_total >= 100 and len(all_comunicados) < int(prev_total * 0.2):
        print(
            f"🚨 ALERTA: volume anormalmente baixo ({len(all_comunicados)} vs {prev_total} anteriores). "
            f"Mantendo {OUTPUT_FILE} anterior intacto para proteger os usuários."
        )
        return

    result = {
        "gerado_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "comunicados": all_comunicados,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    print(
        f"\n🎉 SUCESSO! {len(all_comunicados)} comunicados salvos em {OUTPUT_FILE} "
        f"(preservados do cache: {preserved_from_cache} fundos | disjuntor FE: {'ATIVO' if fe_circuit_open else 'OK'})."
    )


if __name__ == "__main__":
    main()
