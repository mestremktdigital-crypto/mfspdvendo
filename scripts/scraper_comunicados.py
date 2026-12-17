import os
import re
import json
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone

TICKERS_FILE = "tickers.txt"
FIIS_JSON_FILE = "fiis.json"
OUTPUT_FILE = "comunicados.json"

# Units de ações terminadas em 11 (não possuem comunicados de fundos no FundsExplorer)
STOCK_UNITS = {
    "TAEE11", "SANB11", "KLBN11", "BPAC11", "SAPR11", "ALUP11", "ENGI11",
    "TRPL11", "CPLE11", "SULA11", "ELET11", "AESB11", "RPMG11", "PPLA11",
    "GETT11", "BRBI11", "BRGE11", "MODL11", "RNEW11", "TIET11", "BIDI11",
    "IGTI11", "BFRE11", "PTCA11",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
}


def read_fund_tickers():
    """Lê apenas tickers de fundos (FIIs e Fiagros — terminados em 11/11B fora de STOCK_UNITS).
    Evita ~600 requisições 404 desnecessárias de ações no FundsExplorer."""
    if not os.path.exists(TICKERS_FILE):
        print(f"⚠️ Arquivo {TICKERS_FILE} não encontrado.")
        return []
    with open(TICKERS_FILE, "r", encoding="utf-8") as f:
        tickers = []
        seen = set()
        for line in f:
            t = line.strip().upper()
            if not t or t.startswith("#") or t in seen:
                continue
            if t in STOCK_UNITS:
                continue
            if not (t.endswith("11") or t.endswith("11B")):
                continue
            seen.add(t)
            tickers.append(t)
        return tickers


def load_cnpj_map():
    """Carrega {ticker: cnpj_14_digitos} do fiis.json para consulta oficial ao FNET/B3
    quando o FundsExplorer não listar os PDFs (ex: Fiagros)."""
    if not os.path.exists(FIIS_JSON_FILE):
        return {}
    try:
        with open(FIIS_JSON_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        fiis = data.get("fiis", {})
        return {
            t.upper(): re.sub(r"\D", "", str(v.get("cnpj", "")))
            for t, v in fiis.items()
            if v.get("cnpj")
        }
    except Exception as e:
        print(f"⚠️ Erro ao ler CNPJs de {FIIS_JSON_FILE}: {e}")
        return {}


def fetch_fnet_docs_by_cnpj(ticker, cnpj, limit=8):
    """Consulta a API pública oficial do FNET/B3 (CVM) pelo CNPJ do fundo.
    Retorna Relatórios Gerenciais, Informes Mensais, Fatos Relevantes e Avisos aos Cotistas."""
    if not cnpj or len(cnpj) != 14:
        return []

    url = (
        "https://fnet.bmfbovespa.com.br/fnet/publico/pesquisarGerenciadorDocumentosDados"
        f"?d=0&s=0&l={limit}&o%5B0%5D%5BdataEntrega%5D=desc&cnpjFundo={cnpj}"
    )
    req_headers = {
        **HEADERS,
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
    }

    docs = []
    seen_ids = set()
    try:
        req = urllib.request.Request(url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8", errors="ignore"))
        for item in payload.get("data") or []:
            doc_id = str(item.get("id") or "").strip()
            if not doc_id or doc_id in seen_ids:
                continue
            seen_ids.add(doc_id)

            categoria = (item.get("categoriaDocumento") or "").strip()
            tipo_doc = (item.get("tipoDocumento") or "").strip()
            especie = (item.get("especieDocumento") or "").strip()
            data_ref = (item.get("dataReferencia") or "").strip()
            data_entrega_raw = (item.get("dataEntrega") or "").strip()

            # Converte '16/12/2026 14:58' -> '16.12.2026' (mesmo formato do FundsExplorer)
            data_br = data_entrega_raw.split(" ")[0].replace("/", ".") if data_entrega_raw else ""

            tipo_limpo = categoria.split(" - ")[0].strip() if categoria else (tipo_doc or "Comunicado")
            partes_titulo = [p for p in [tipo_limpo, tipo_doc, especie] if p]
            # Remove duplicatas preservando ordem
            partes_unicas = list(dict.fromkeys(partes_titulo))
            titulo = ", ".join(partes_unicas)
            if data_ref:
                # Exibe mês/ano de referência quando disponível (ex: 12/2026)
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
    except Exception as e:
        print(f"    ⚠️ [FNET] Falha ao buscar docs de {ticker} (CNPJ {cnpj}): {e}")

    return docs


def fetch_comunicados_for_ticker(ticker, cnpj="", retries=2):
    url = f"https://www.fundsexplorer.com.br/funds/{ticker.lower()}"

    comunicados = []
    seen_keys = set()
    docs_count = 0

    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=12) as response:
                html = response.read().decode("utf-8", errors="ignore")

                if 'id="comunicados"' in html:
                    section = html.split('id="comunicados"')[1][:30000]

                    # 1. Documentos PDF (Fatos Relevantes, Relatórios, Informes)
                    regex_doc = re.compile(r'<a href="([^"]+)"[^>]*>([^<]+)</a>\s*<p>([^<]+)</p>')
                    matches_doc = regex_doc.findall(section)

                    for match in matches_doc:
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
                            id_doc = url_original.split("id=")[1].split("&")[0]
                        if not id_doc:
                            id_doc = str(abs(hash(url_original)))[:9]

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

                    # 2. Rendimento mais recente (Aviso aos Cotistas)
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

                        key = (ticker, rend_url, titulo)
                        if key not in seen_keys:
                            seen_keys.add(key)
                            comunicados.append({
                                "id": f"c_{ticker}_rend_latest",
                                "ticker": ticker,
                                "tipo": "Aviso aos Cotistas",
                                "titulo": titulo,
                                "data": data_base,
                                "urlOriginal": rend_url,
                                "resumoIa": None,
                            })
                break

        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries:
                time.sleep(2)
                continue
            elif e.code in (404, 500):
                break
        except Exception:
            if attempt < retries:
                time.sleep(1)
                continue

    # Fallback oficial FNET/B3: essencial para Fiagros (onde FundsExplorer não exibe links PDF)
    if docs_count == 0 and cnpj:
        fnet_docs = fetch_fnet_docs_by_cnpj(ticker, cnpj, limit=8)
        for d in fnet_docs:
            key = (ticker, d["urlOriginal"])
            if key not in seen_keys:
                seen_keys.add(key)
                comunicados.append(d)

    return ticker, comunicados


def main():
    tickers = read_fund_tickers()
    if not tickers:
        print("⚠️ Nenhum ticker de fundo encontrado em tickers.txt")
        return

    cnpj_map = load_cnpj_map()
    print(
        f"📌 Processando {len(tickers)} fundos (FIIs + Fiagros; ações ignoradas) "
        f"| {len(cnpj_map)} CNPJs disponíveis para fallback FNET/B3..."
    )

    all_comunicados = []
    total = len(tickers)

    for i, ticker in enumerate(tickers, start=1):
        print(f"🚀 [{i}/{total}] Processando {ticker}...")
        _, comunicados = fetch_comunicados_for_ticker(ticker, cnpj=cnpj_map.get(ticker, ""))
        if comunicados:
            all_comunicados.extend(comunicados)
            print(f"  └─ {len(comunicados)} comunicados obtidos")
        else:
            print("  └─ Nenhum comunicado encontrado")
        time.sleep(0.5)

    result = {
        "gerado_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "comunicados": all_comunicados,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    print(f"\n🎉 SUCESSO! {len(all_comunicados)} comunicados salvos em {OUTPUT_FILE}.")


if __name__ == "__main__":
    main()
