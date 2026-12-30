"""Uma frase em português sobre cada empresa ou criptomoeda: o que é e o que faz.

As mais acompanhadas têm uma descrição escrita à mão. As restantes ficam descritas com os dados públicos que a app
já recolhe (setor, indústria, país, dimensão, número de trabalhadores; nas cripto, categorias e ranking).
"""
from __future__ import annotations

PROFILES = {
    # tecnologia
    "NVDA": "Desenha os chips (GPU) que treinam e correm a inteligência artificial nos centros de dados; também faz placas gráficas para jogos e chips para carros.",
    "AAPL": "Fabrica o iPhone, o Mac, o iPad e o Apple Watch, e ganha cada vez mais com serviços como a App Store, o iCloud e o Apple Music.",
    "MSFT": "Dona do Windows, do Office e do LinkedIn; o maior negócio é a nuvem Azure, onde também vende a inteligência artificial da OpenAI.",
    "GOOGL": "Alphabet, dona do Google: vive da publicidade na pesquisa e no YouTube, e cresce com a nuvem Google Cloud e a IA Gemini.",
    "GOOG": "Alphabet, dona do Google: vive da publicidade na pesquisa e no YouTube, e cresce com a nuvem Google Cloud e a IA Gemini.",
    "AMZN": "A maior loja online do mundo; o negócio mais lucrativo é a nuvem AWS, e também tem publicidade, Prime Video e Alexa.",
    "META": "Dona do Facebook, Instagram e WhatsApp; ganha com publicidade e investe em inteligência artificial e óculos inteligentes.",
    "AVGO": "Broadcom: chips para redes, telemóveis e centros de dados (incluindo chips de IA feitos à medida) e software para empresas (VMware).",
    "TSLA": "Fabrica carros elétricos e baterias para casas e empresas; aposta em condução autónoma, robotáxis e robôs humanoides.",
    "NFLX": "O maior serviço de streaming de séries e filmes, com mais de 300 milhões de assinantes e publicidade a crescer.",
    "AMD": "Desenha processadores para computadores e servidores e chips de inteligência artificial que concorrem com os da Nvidia.",
    "INTC": "Intel: fabrica processadores para computadores e servidores e está a construir fábricas de chips para outras empresas.",
    "TSM": "TSMC, de Taiwan: a maior fábrica de chips do mundo, faz os chips da Apple, Nvidia e AMD.",
    "ASML": "Empresa holandesa que faz as únicas máquinas do mundo capazes de fabricar os chips mais avançados.",
    "QCOM": "Qualcomm: chips e patentes para telemóveis (Snapdragon), e também para carros e computadores.",
    "MU": "Micron: fabrica memória (DRAM e armazenamento), essencial para a IA e os computadores.",
    "ARM": "Desenha a arquitetura dos chips usados em quase todos os telemóveis e, cada vez mais, em computadores e servidores.",
    "SMCI": "Super Micro: monta servidores para centros de dados, sobretudo para inteligência artificial.",
    "ORCL": "Oracle: bases de dados e software de gestão para empresas, e uma nuvem a crescer com os centros de dados de IA.",
    "CRM": "Salesforce: o software de gestão de clientes (CRM) mais usado pelas empresas, agora com agentes de IA.",
    "ADBE": "Adobe: Photoshop, Acrobat (PDF) e outras ferramentas para criar imagens, vídeos e documentos.",
    "IBM": "Software e serviços de informática para grandes empresas, nuvem híbrida e investigação em computação quântica.",
    "CSCO": "Cisco: equipamento de redes (routers, switches) e segurança informática para empresas.",
    "PLTR": "Palantir: software de análise de dados e inteligência artificial para governos, forças armadas e empresas.",
    "NOW": "ServiceNow: software para automatizar processos dentro das empresas (informática, recursos humanos, apoio ao cliente).",
    "SNOW": "Snowflake: plataforma na nuvem para guardar e analisar grandes volumes de dados.",
    "CRWD": "CrowdStrike: cibersegurança, protege computadores e servidores das empresas contra ataques.",
    "PANW": "Palo Alto Networks: cibersegurança para empresas (firewalls, nuvem e proteção com IA).",
    "AMAT": "Applied Materials: máquinas para fabricar chips.",
    "LRCX": "Lam Research: máquinas para fabricar chips.",
    "SHOP": "Shopify: plataforma para qualquer pessoa ou empresa criar a sua loja online.",
    "UBER": "Uber: transporte de passageiros e entrega de comida (Uber Eats) através da aplicação.",
    "ABNB": "Airbnb: plataforma de alojamento local, onde particulares alugam casas a turistas.",
    "SPOT": "Spotify: o maior serviço de música e podcasts por assinatura do mundo.",
    "PYPL": "PayPal: pagamentos online e a aplicação Venmo.",
    "COIN": "Coinbase: a maior corretora de criptomoedas dos EUA.",
    "MSTR": "Strategy (antiga MicroStrategy): empresa de software que se transformou na maior detentora de Bitcoin entre as empresas cotadas.",
    "HOOD": "Robinhood: aplicação para comprar ações e criptomoedas sem comissões.",
    "BABA": "Alibaba: o maior grupo de comércio online da China, com nuvem e pagamentos.",
    # finanças
    "JPM": "JPMorgan Chase: o maior banco dos EUA, com contas, cartões, crédito, banca de investimento e gestão de fortunas.",
    "BAC": "Bank of America: um dos maiores bancos dos EUA.",
    "GS": "Goldman Sachs: banco de investimento, negociação em bolsa e gestão de fortunas.",
    "MS": "Morgan Stanley: banco de investimento e gestão de fortunas.",
    "V": "Visa: a maior rede de pagamentos com cartão do mundo; ganha uma pequena comissão em cada pagamento.",
    "MA": "Mastercard: rede mundial de pagamentos com cartão.",
    "BRK-B": "Berkshire Hathaway, de Warren Buffett: dona de seguradoras, caminhos de ferro e energia, e grande acionista da Apple e da Coca-Cola.",
    # consumo
    "WMT": "Walmart: a maior cadeia de supermercados do mundo, com comércio online e publicidade a crescer.",
    "COST": "Costco: hipermercados por assinatura com preços baixos.",
    "KO": "Coca-Cola: refrigerantes e outras bebidas vendidas em todo o mundo.",
    "PEP": "PepsiCo: refrigerantes (Pepsi) e snacks (Lay's, Doritos).",
    "MCD": "McDonald's: a maior cadeia de restaurantes de comida rápida do mundo.",
    "NKE": "Nike: a maior marca de calçado e roupa desportiva do mundo.",
    "DIS": "Disney: parques temáticos, estúdios de cinema (Marvel, Pixar, Star Wars) e o streaming Disney+.",
    "SBUX": "Starbucks: a maior cadeia de cafés do mundo.",
    "RACE": "Ferrari: carros desportivos de luxo, com margens de lucro muito altas.",
    # saúde
    "LLY": "Eli Lilly: farmacêutica dos medicamentos para a diabetes e a obesidade (Mounjaro, Zepbound).",
    "NVO": "Novo Nordisk: farmacêutica dinamarquesa do Ozempic e do Wegovy.",
    "UNH": "UnitedHealth: o maior grupo de seguros de saúde dos EUA.",
    "JNJ": "Johnson & Johnson: medicamentos e dispositivos médicos.",
    "PFE": "Pfizer: farmacêutica de medicamentos e vacinas.",
    # energia e indústria
    "XOM": "ExxonMobil: a maior petrolífera dos EUA.",
    "CVX": "Chevron: petrolífera dos EUA.",
    "BA": "Boeing: fabrica aviões comerciais e equipamento militar e espacial.",
    "CAT": "Caterpillar: máquinas de construção e mineração e motores.",
    "GE": "GE Aerospace: motores para aviões.",
    "PLUG": "Plug Power: pilhas de combustível e hidrogénio verde.",
    # telecom
    "T": "AT&T: operadora de telemóveis e internet nos EUA.",
    "VZ": "Verizon: operadora de telemóveis e internet nos EUA.",
    "SPY": "Fundo (ETF) que replica o S&P 500, as 500 maiores empresas dos EUA: é a referência do mercado de ações.",
    # cripto
    "BTC": "Bitcoin: a primeira e maior criptomoeda, com oferta limitada a 21 milhões; usada como reserva de valor (\"ouro digital\").",
    "ETH": "Ethereum: a maior rede de contratos inteligentes, onde correm aplicações financeiras (DeFi), stablecoins e tokens; o ether paga as operações.",
    "XRP": "XRP: criptomoeda da Ripple, pensada para transferências internacionais rápidas e baratas entre bancos.",
    "BNB": "BNB: criptomoeda da Binance, a maior corretora do mundo; paga taxas na corretora e na sua rede (BNB Chain).",
    "SOL": "Solana: rede de contratos inteligentes muito rápida e barata, popular para aplicações, pagamentos e memecoins.",
    "DOGE": "Dogecoin: começou como piada e tornou-se uma das maiores memecoins, muito sensível às redes sociais e a Elon Musk.",
    "ADA": "Cardano: rede de contratos inteligentes construída com base em investigação académica.",
    "LINK": "Chainlink: leva dados do mundo real (preços, resultados) para dentro das redes de criptomoedas.",
    "AVAX": "Avalanche: rede de contratos inteligentes rápida, usada também por bancos para testar ativos digitais.",
    "LTC": "Litecoin: uma das criptomoedas mais antigas, uma versão mais rápida e barata do Bitcoin para pagamentos.",
    "DOT": "Polkadot: rede que liga várias blockchains entre si.",
    "TON": "Toncoin: criptomoeda ligada ao Telegram, usada para pagamentos e aplicações dentro da aplicação.",
    "SHIB": "Shiba Inu: memecoin inspirada no Dogecoin, muito especulativa.",
    "PEPE": "Pepe: memecoin baseada num meme da internet, muito especulativa.",
    "BCH": "Bitcoin Cash: versão do Bitcoin criada em 2017 para pagamentos mais baratos.",
    "XLM": "Stellar: rede para pagamentos internacionais e emissão de moedas digitais.",
    "UNI": "Uniswap: a maior corretora descentralizada (sem intermediários) da rede Ethereum.",
    "AAVE": "Aave: a maior plataforma descentralizada para emprestar e pedir emprestado criptomoedas.",
    "NEAR": "NEAR: rede de contratos inteligentes focada em facilidade de uso e inteligência artificial.",
    "APT": "Aptos: rede de contratos inteligentes rápida, criada por antigos engenheiros da Meta.",
    "SUI": "Sui: rede de contratos inteligentes rápida, criada por antigos engenheiros da Meta.",
    "ARB": "Arbitrum: rede que torna as operações na Ethereum mais rápidas e baratas.",
    "ATOM": "Cosmos: rede que permite criar e ligar várias blockchains.",
    "ICP": "Internet Computer: rede que pretende alojar aplicações e sites inteiros numa blockchain.",
    "FIL": "Filecoin: rede de armazenamento de ficheiros descentralizado.",
    "HBAR": "Hedera: rede rápida gerida por um conselho de grandes empresas (Google, IBM e outras).",
    "INJ": "Injective: rede pensada para aplicações financeiras e negociação descentralizada.",
    "ONDO": "Ondo: leva para a blockchain ativos tradicionais, como títulos do Tesouro dos EUA.",
    "RENDER": "Render: rede que aluga capacidade de placas gráficas para gráficos 3D e inteligência artificial.",
}

SECTORS = {
    "Technology": "tecnologia", "Communication Services": "comunicações e media", "Consumer Cyclical": "consumo",
    "Consumer Defensive": "bens essenciais", "Healthcare": "saúde", "Financial Services": "serviços financeiros",
    "Energy": "energia", "Industrials": "indústria", "Basic Materials": "matérias-primas", "Real Estate": "imobiliário",
    "Utilities": "eletricidade, gás e água",
}
INDUSTRY = {
    "Semiconductors": "chips (semicondutores)", "Semiconductor Equipment & Materials": "máquinas e materiais para fabricar chips",
    "Software—Infrastructure": "software de infraestrutura", "Software - Infrastructure": "software de infraestrutura",
    "Software—Application": "software para empresas", "Software - Application": "software para empresas",
    "Consumer Electronics": "eletrónica de consumo", "Internet Content & Information": "internet e conteúdos",
    "Internet Retail": "comércio online", "Auto Manufacturers": "fabrico de automóveis", "Banks—Diversified": "banca",
    "Banks - Diversified": "banca", "Banks—Regional": "banca regional", "Banks - Regional": "banca regional",
    "Entertainment": "entretenimento", "Drug Manufacturers—General": "farmacêutica", "Drug Manufacturers - General": "farmacêutica",
    "Biotechnology": "biotecnologia", "Medical Devices": "dispositivos médicos", "Medical Instruments & Supplies": "material médico",
    "Healthcare Plans": "seguros de saúde", "Diagnostics & Research": "diagnóstico e investigação",
    "Oil & Gas Integrated": "petróleo e gás", "Oil & Gas E&P": "exploração de petróleo e gás", "Oil & Gas Midstream": "transporte de petróleo e gás",
    "Aerospace & Defense": "aeronáutica e defesa", "Discount Stores": "hipermercados", "Credit Services": "pagamentos e crédito",
    "Insurance—Diversified": "seguros", "Insurance - Diversified": "seguros", "Insurance—Property & Casualty": "seguros",
    "Insurance - Property & Casualty": "seguros", "Insurance—Life": "seguros de vida", "Insurance - Life": "seguros de vida",
    "Restaurants": "restauração", "Beverages—Non-Alcoholic": "bebidas", "Beverages - Non-Alcoholic": "bebidas",
    "Household & Personal Products": "higiene e produtos para a casa", "Telecom Services": "telecomunicações",
    "Utilities—Regulated Electric": "eletricidade", "Utilities - Regulated Electric": "eletricidade", "Utilities—Renewable": "energia renovável",
    "Utilities - Renewable": "energia renovável", "Asset Management": "gestão de fundos", "Capital Markets": "banca de investimento e corretagem",
    "Specialty Retail": "lojas especializadas", "Information Technology Services": "serviços de informática",
    "Communication Equipment": "equipamento de comunicações", "Electronic Components": "componentes eletrónicos", "Solar": "energia solar",
    "Specialty Industrial Machinery": "maquinaria industrial", "Airlines": "aviação comercial", "Railroads": "caminhos de ferro",
    "Travel Services": "viagens", "Packaged Foods": "alimentação", "Tobacco": "tabaco", "Apparel Retail": "lojas de roupa",
    "Footwear & Accessories": "calçado e acessórios", "Home Improvement Retail": "bricolage e casa", "Gold": "ouro",
    "Steel": "aço", "Chemicals": "química", "Specialty Chemicals": "química especializada", "Building Products & Equipment": "materiais de construção",
    "Engineering & Construction": "engenharia e construção", "Leisure": "lazer", "Gambling": "jogo", "Resorts & Casinos": "hotéis e casinos",
    "Electronic Gaming & Multimedia": "videojogos", "Advertising Agencies": "publicidade", "Broadcasting": "televisão e rádio",
    "Real Estate Services": "serviços imobiliários", "Integrated Freight & Logistics": "logística e transportes",
    "Farm & Heavy Construction Machinery": "máquinas agrícolas e de construção", "Uranium": "urânio", "Computer Hardware": "computadores e servidores",
    "Scientific & Technical Instruments": "instrumentos científicos", "Financial Data & Stock Exchanges": "bolsas e dados financeiros",
    "Mortgage Finance": "crédito à habitação", "Shell Companies": "empresa de fachada para fusões (SPAC)",
    "Security & Protection Services": "segurança", "Auto Parts": "peças para automóveis", "Lodging": "hotelaria",
    "Grocery Stores": "supermercados", "Department Stores": "grandes armazéns", "Luxury Goods": "luxo",
    "Electrical Equipment & Parts": "equipamento elétrico", "Marine Shipping": "transporte marítimo", "Trucking": "transporte rodoviário",
}
# setores do Finnhub (finnhubIndustry) em português
FINNHUB_PT = {
    "Aerospace & Defense": "aeroespacial e defesa", "Airlines": "aviação", "Auto Components": "peças para automóveis",
    "Automobiles": "automóveis", "Banking": "banca", "Beverages": "bebidas", "Biotechnology": "biotecnologia",
    "Building": "materiais de construção", "Chemicals": "química", "Commercial Services & Supplies": "serviços a empresas",
    "Communications": "comunicações", "Construction": "construção", "Consumer products": "produtos de consumo",
    "Distributors": "distribuição", "Diversified Consumer Services": "serviços ao consumidor", "Electrical Equipment": "equipamento elétrico",
    "Energy": "energia", "Financial Services": "serviços financeiros", "Food Products": "alimentação", "Health Care": "saúde",
    "Hotels, Restaurants & Leisure": "hotéis, restauração e lazer", "Hotels Restaurants & Leisure": "hotéis, restauração e lazer",
    "Industrial Conglomerates": "conglomerados industriais", "Insurance": "seguros", "Leisure Products": "lazer",
    "Life Sciences Tools & Services": "equipamento para ciências da vida", "Logistics & Transportation": "logística e transportes",
    "Machinery": "máquinas", "Marine": "transporte marítimo", "Media": "media", "Metals & Mining": "metais e mineração",
    "Packaging": "embalagens", "Pharmaceuticals": "farmacêutica", "Professional Services": "serviços profissionais",
    "Real Estate": "imobiliário", "Retail": "retalho", "Road & Rail": "transporte rodoviário e ferroviário",
    "Semiconductors": "semicondutores", "Technology": "tecnologia", "Telecommunication": "telecomunicações",
    "Textiles, Apparel & Luxury Goods": "moda e luxo", "Textiles Apparel & Luxury Goods": "moda e luxo", "Tobacco": "tabaco",
    "Trading Companies & Distributors": "distribuição industrial", "Transportation Infrastructure": "infraestruturas de transporte",
    "Utilities": "eletricidade, gás e água",
}


def sector_pt(sector: str | None) -> str | None:
    """Setor em português, com maiúscula ('Chemicals' -> 'Química'); None se não houver."""
    if not sector or sector in ("N/A", "Outros"):
        return None
    t = SECTORS.get(sector) or FINNHUB_PT.get(sector) or INDUSTRY.get(sector) or sector
    return t[:1].upper() + t[1:]


COUNTRY = {"United States": "EUA", "Netherlands": "Países Baixos", "Taiwan": "Taiwan", "China": "China", "United Kingdom": "Reino Unido",
           "Germany": "Alemanha", "France": "França", "Canada": "Canadá", "Japan": "Japão", "Israel": "Israel", "Ireland": "Irlanda",
           "Switzerland": "Suíça", "Denmark": "Dinamarca", "Italy": "Itália", "Spain": "Espanha", "Portugal": "Portugal",
           "Brazil": "Brasil", "India": "Índia", "South Korea": "Coreia do Sul", "Australia": "Austrália", "Singapore": "Singapura"}


def _big(x: float | None) -> str | None:
    if not x:
        return None
    for div, suf in ((1e12, " biliões"), (1e9, " mil milhões"), (1e6, " milhões")):
        if x >= div:
            return f"{x / div:.1f}".replace(".0", "").replace(".", ",") + suf
    return None


def describe(symbol: str, name: str | None, fund: dict | None, crypto: bool) -> str:
    """Descrição curta (1 frase) e factos rápidos, sempre em português."""
    f = fund or {}
    name = (name or "").strip().rstrip(".") or None
    base = PROFILES.get(symbol)
    facts = []
    if crypto:
        if f.get("rank"):
            facts.append(f"n.º {f['rank']} em capitalização")
        if f.get("market_cap"):
            facts.append(f"vale {_big(f['market_cap'])} de dólares")
        if not base:
            cats = [c for c in (f.get("categories") or []) if c and "Ecosystem" not in c and "Portfolio" not in c][:2]
            base = f"{name or symbol}: criptomoeda" + (f" ({', '.join(cats)})" if cats else "") + "."
    else:
        ctry = COUNTRY.get(f.get("country") or "", f.get("country") or "")
        if not base:
            ind = INDUSTRY.get(f.get("industry") or "") or (f.get("industry") or "").lower()
            sec = SECTORS.get(f.get("sector") or "") or FINNHUB_PT.get(f.get("sector") or "")
            what = ind or sec
            # o nome já está no topo da ficha: não se repete
            base = (f"Empresa de {what}" + (f" ({ctry})" if ctry else "") + ".") if what else (f"Empresa com sede em: {ctry}." if ctry else "")
        if f.get("market_cap"):
            facts.append(f"vale {_big(f['market_cap'])} de dólares")
        if f.get("employees"):
            facts.append(f"{f['employees']:,} trabalhadores".replace(",", " "))
    tail = " · ".join(x for x in facts if x)
    out = (base + (" " + tail[:1].upper() + tail[1:] + "." if tail else "")).strip()
    return out.replace("vale ", "Vale ", 1) if out.startswith("vale ") else out
