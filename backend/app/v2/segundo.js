/* O vigia ao segundo da Hot Assets. Corre na Cloudflare do dono, sempre ligado, mesmo com o Mac desligado.
 *
 * Não decide nada: recebe da app uma lista de preços a vigiar ("níveis"), cada um já com o texto do aviso, e avisa o telemóvel no momento em
 * que o preço lá chega. Também acorda a análise no GitHub e mostra os preços ao vivo na página do telemóvel.
 *
 * - Cripto: preços da Binance (reservas: Kraken e Coinbase), de 2 em 2 segundos, 24 horas por dia.
 * - Ações: negócios da Finnhub em direto, só com a bolsa americana aberta (reserva: cotações da Finnhub, uma a uma).
 * - Guarda também o cofre do dono: a entrada da página (só a marca da palavra-passe) e a carteira, cifrada. Não a consegue abrir.
 * - Um só objeto, sempre o mesmo. Trabalha em turnos de 50 segundos: cada turno marca o seguinte, e um relógio de 5 em 5 minutos
 *   volta a pô-lo a andar se algum falhar.
 */
import { DurableObject } from "cloudflare:workers";

const TURNO = 50_000, PASSO = 2_250, MAX_PAGINAS = 30, DIA = 86_400_000;
const BINANCE = ["https://data-api.binance.vision", "https://api.binance.com"];
const KRAKEN = "https://api.kraken.com", COINBASE = "https://api.exchange.coinbase.com";
const espera = (ms) => new Promise((r) => setTimeout(r, ms));
const resposta = (x, s = 200, h = {}) => new Response(JSON.stringify(x), { status: s, headers: { "content-type": "application/json", "cache-control": "no-store", ...h } });
const DO_DONO = ["/sal", "/entrar", "/sair", "/eu", "/livro", "/telemovel"]; // o que a página do telemóvel pode pedir
const COMPRA = /^\d+:(pos|neg)$/, PUSH = /^https:\/\/([a-z0-9-]+\.)*(push\.apple\.com|fcm\.googleapis\.com|push\.services\.mozilla\.com|notify\.windows\.com)\//;

// ------------------------------------------------------------------ números e datas à portuguesa
function num(x) {
  const a = Math.abs(x), d = a >= 10 ? 2 : a >= 1 ? 3 : a > 0 ? Math.min(10, 3 - Math.floor(Math.log10(a))) : 2;
  const [i, f] = a.toFixed(d).split(".");
  return (x < 0 ? "−" : "") + i.replace(/\B(?=(\d{3})+$)/g, "\u202f") + "," + f;
}
const horaLisboa = (t) => Number(new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Lisbon", hour: "2-digit", hourCycle: "h23" }).format(t));
const diaLisboa = (t) => new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/Lisbon" }).format(t);

// ------------------------------------------------------------------ avisos (Web Push: RFC 8291 e 8292)
const te = new TextEncoder();
const de64 = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const b64 = (b) => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const junta = (...v) => { const r = new Uint8Array(v.reduce((s, x) => s + x.length, 0)); let o = 0; for (const x of v) { r.set(x, o); o += x.length; } return r; };

async function hkdf(sal, ikm, info, n) {
  const k = await crypto.subtle.importKey("raw", ikm, "HKDF", false, ["deriveBits"]);
  return new Uint8Array(await crypto.subtle.deriveBits({ name: "HKDF", hash: "SHA-256", salt: sal, info }, k, n * 8));
}

async function cifra(sub, texto) {
  const ua = de64(sub.p256dh), auth = de64(sub.auth);
  const par = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
  const pub = new Uint8Array(await crypto.subtle.exportKey("raw", par.publicKey));
  const dele = await crypto.subtle.importKey("raw", ua, { name: "ECDH", namedCurve: "P-256" }, false, []);
  const z = new Uint8Array(await crypto.subtle.deriveBits({ name: "ECDH", public: dele }, par.privateKey, 256));
  const ikm = await hkdf(auth, z, junta(te.encode("WebPush: info\0"), ua, pub), 32), sal = crypto.getRandomValues(new Uint8Array(16));
  const k = await crypto.subtle.importKey("raw", await hkdf(sal, ikm, te.encode("Content-Encoding: aes128gcm\0"), 16), "AES-GCM", false, ["encrypt"]);
  const iv = await hkdf(sal, ikm, te.encode("Content-Encoding: nonce\0"), 12);
  const c = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, k, junta(te.encode(texto), new Uint8Array([2]))));
  return junta(sal, new Uint8Array([0, 0, 16, 0, 65]), pub, c);
}

async function vapid(priv, pub, endpoint, dono) {
  const p = de64(pub), jwk = { kty: "EC", crv: "P-256", d: priv, x: b64(p.slice(1, 33)), y: b64(p.slice(33)), ext: true };
  const k = await crypto.subtle.importKey("jwk", jwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["sign"]);
  const j = (x) => b64(te.encode(JSON.stringify(x)));
  const t = `${j({ typ: "JWT", alg: "ES256" })}.${j({ aud: new URL(endpoint).origin, exp: Math.floor(Date.now() / 1000) + 12 * 3600, sub: dono })}`;
  return `vapid t=${t}.${b64(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, k, te.encode(t)))}, k=${pub}`;
}

// ------------------------------------------------------------------ o vigia
export class Vigia extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.p = {}; // símbolo -> { p: preço, t: quando }
    this.antes = {}; // o que já foi mostrado às páginas
    this.vistos = {}; // nível -> quando começou a estar cumprido
    this.pausa = {}; // fonte -> até quando não se tenta
    ctx.blockConcurrencyWhile(async () => {
      const g = await ctx.storage.get(["dono", "mercado", "marcas", "volta", "pedido", "mortos", "cofre", "sessoes", "livro", "novos", "erradas"]);
      this.dono = g.get("dono") ?? {};
      this.mercado = g.get("mercado") ?? {};
      this.marcas = g.get("marcas") ?? {};
      this.volta = g.get("volta") ?? 0; // última vez que a análise do GitHub deu sinal
      this.pedido = g.get("pedido") ?? 0; // última vez que a acordámos
      this.mortos = g.get("mortos") ?? [];
      this.cofre = g.get("cofre") ?? null; // { sal, voltas, prova, k }
      this.sessoes = g.get("sessoes") ?? {}; // marca da sessão -> { n: nome, em }
      this.livro = g.get("livro") ?? null; // { v, c, em }: as compras, cifradas
      this.novos = g.get("novos") ?? []; // telemóveis que ligaram os avisos e o Mac ainda não conhece
      this.erradas = g.get("erradas") ?? []; // tentativas erradas da última hora
    });
  }

  async fetch(r) {
    const u = new URL(r.url);
    if (u.pathname === "/ao-vivo") return this.pagina(r);
    if (u.pathname === "/entrega") return this.entrega(r);
    if (DO_DONO.includes(u.pathname) && !r.headers.get("x-ha-chave")) return this.doDono(r, u.pathname);
    if (u.pathname === "/guardado") return resposta({ tem: !!this.cofre, livro: this.livro, novos: this.novos, sessoes: Object.values(this.sessoes) });
    if (u.pathname === "/entregas") return resposta({ v: await this.caixa() });
    if (u.pathname === "/acorda") { await this.acorda(); return resposta({ ok: true }); }
    if (u.pathname === "/estado") return resposta({ em: Date.now(), precos: Object.fromEntries(Object.entries(this.p).map(([s, x]) => [s, x.t])), niveis: this.niveis().length, telemoveis: this.telemoveis().length, mortos: this.mortos, volta: this.volta, pedido: this.pedido, bolsa: this.aberta(), fonte: this.fonte ?? null, recusas: this.recusas, github: this.erroGh ?? null, marcas: Object.keys(this.marcas) });
    const b = await r.json();
    if (u.pathname === "/dono") { // o que já foi avisado antes de haver vigia não volta a sair
      for (const m of b.feitas ?? []) this.marcas[m] ??= Date.now();
      await this.ctx.storage.put("marcas", this.marcas);
      delete b.feitas;
      const t = new Set((b.push?.subs ?? []).map((q) => q.endpoint)); // o que o telemóvel mudou e o Mac ainda não viu não se perde
      this.novos = this.novos.filter((q) => !t.has(q.endpoint));
      if (b.push && this.novos.length) b.push.subs = [...(b.push.subs ?? []), ...this.novos];
      if (this.livro && (b.livro ?? 0) < this.livro.v) b.niveis = [...(b.niveis ?? []).filter((n) => !COMPRA.test(n.m)), ...(this.dono.niveis ?? []).filter((n) => COMPRA.test(n.m))];
      await this.mudou(b.niveis);
      this.dono = b;
      const vivos = new Set((b.push?.subs ?? []).map((q) => q.endpoint));
      this.mortos = this.mortos.filter((m) => vivos.has(m));
      await this.ctx.storage.put({ dono: b, mortos: this.mortos, novos: this.novos });
    } else if (u.pathname === "/mercado") {
      if ((b.em ?? 0) >= (this.mercado.em ?? 0)) { this.mercado = b; this.topo = {}; await this.ctx.storage.put("mercado", b); }
      if (b.origem === "github") { this.volta = Date.now(); await this.ctx.storage.put("volta", this.volta); }
    } else if (u.pathname === "/cofre") { // o Mac escolheu (ou tirou) a palavra-passe: quem estava dentro sai
      this.cofre = b.sal ? { sal: b.sal, voltas: b.voltas, prova: b.prova, k: b.k } : null;
      this.sessoes = {}; this.erradas = []; this.livro = null;
      await this.ctx.storage.delete(["livro", "carteira"]);
      await this.ctx.storage.put({ cofre: this.cofre, sessoes: {}, erradas: [] });
      return resposta({ ok: true });
    } else if (u.pathname === "/livro") return this.gravaLivro(b, {});
    else if (u.pathname === "/carteira") { // as contas da carteira, feitas pela análise e cifradas para o dono
      await this.ctx.storage.put("carteira", { c: String(b.c), em: b.em });
      return resposta({ ok: true });
    } else if (u.pathname === "/avisa") {
      if (b.m && this.marcas[this.nome(b.m)]) return resposta({ foi: true, ja: true });
      const foi = await this.avisa(b);
      if (foi && b.m) await this.marca(b.m);
      return resposta({ foi });
    } else return resposta({ erro: "não existe" }, 404);
    await this.acorda();
    this.liga();
    return resposta({ ok: true, niveis: this.niveis().length });
  }

  async acorda() {
    if (!this.turno && (await this.ctx.storage.getAlarm()) === null) await this.ctx.storage.setAlarm(Date.now() + 100);
  }

  /** Um turno: 50 segundos a ler preços. O seguinte fica logo marcado, para nada o deixar parado. */
  async alarm() {
    if (!this.dono.push && !this.mercado.em) return; // ainda não há nada para vigiar
    this.turno = true;
    const fim = Date.now() + TURNO;
    await this.ctx.storage.setAlarm(fim + 5_000);
    let pedidos = 0; // o limite grátis é de 50 pedidos para fora por turno
    try {
      this.arruma();
      await this.analise((this.contas ?? 0) > this.volta).then((x) => { pedidos += x; });
      while (Date.now() < fim) {
        const t = Date.now();
        if (pedidos < 32) pedidos += await this.cripto();
        this.liga();
        if (pedidos < 36) pedidos += await this.reserva();
        this.ve();
        this.mostra();
        await espera(Math.max(200, PASSO - (Date.now() - t)));
      }
    } finally {
      this.turno = false;
      await this.ctx.storage.setAlarm(Date.now() + 50);
    }
  }

  // ---------------------------------------------------------------- preços
  niveis() { return [...(this.dono.niveis ?? []), ...(this.mercado.niveis ?? [])]; }
  moedas() { return [...new Set([...Object.keys(this.mercado.cripto ?? {}), ...Object.keys(this.dono.cripto ?? {})])]; }
  par(s) { return (this.mercado.cripto ?? {})[s] ?? (this.dono.cripto ?? {})[s]; }
  acoes() { return [...new Set([...(this.dono.acoes ?? []), ...(this.mercado.acoes ?? [])])].slice(0, 45); }
  eCripto(s) { return !!this.par(s); }
  aberta(t = Date.now()) { return (this.mercado.sessoes ?? []).some(([a, b]) => t >= a && t < b); }
  poe(s, p, t) { if (p > 0 && Number.isFinite(p)) this.p[s] = { p, t }; }

  /** Cada fonte recusa por razões suas (há serviços que barram a Cloudflare): se uma falha 3 vezes, descansa e passa-se à seguinte. */
  async cripto() {
    const v = this.moedas(), agora = Date.now();
    if (!v.length) return 0;
    const f = Object.keys(this.fontes).find((k) => agora >= (this.pausa[k] ?? 0)) ?? "coinbase";
    try {
      const n = await this.fontes[f](v);
      this.falhas[f] = 0;
      this.fonte = f;
      return n;
    } catch (e) {
      const m = String(e.message ?? e).slice(0, 60), barrada = /\b(401|403|418|451)\b/.test(m);
      this.recusas[f] = m;
      if ((this.falhas[f] = (this.falhas[f] ?? 0) + 1) >= 3) { this.pausa[f] = agora + (barrada ? 60 : 3) * 60_000; this.falhas[f] = 0; }
      return 1;
    }
  }
  falhas = {};
  recusas = {};
  fontes = {
    binance: async (v) => {
      const q = encodeURIComponent(JSON.stringify(v.map((s) => this.par(s)))), de = Object.fromEntries(v.map((s) => [this.par(s), s]));
      const r = await fetch(`${BINANCE[(this.falhas.binance ?? 0) % 2]}/api/v3/ticker/price?symbols=${q}`, { signal: AbortSignal.timeout(4_000) });
      if (!r.ok) throw new Error(`${r.status}`);
      const t = Date.now();
      for (const x of await r.json()) this.poe(de[x.symbol], Number(x.price), t);
      return 1;
    },
    kraken: async (v) => { // o meio entre quem compra e quem vende: nas moedas menos trocadas, o último negócio pode ser velho
      const r = await fetch(`${KRAKEN}/0/public/Ticker?pair=${v.map((s) => ({ BTC: "XBT", DOGE: "XDG" }[s] ?? s) + "USD").join(",")}`, { headers: { "user-agent": "HotAssets" }, signal: AbortSignal.timeout(4_000) });
      if (!r.ok) throw new Error(`${r.status}`);
      const x = await r.json(), t = Date.now();
      if (!Object.keys(x.result ?? {}).length) throw new Error(String(x.error?.[0] ?? "vazio"));
      for (const [k, q] of Object.entries(x.result)) {
        const b = k.replace(/^X(.+)ZUSD$/, "$1").replace(/USD$/, ""), a = Number(q.a[0]), c = Number(q.b[0]);
        this.poe({ XBT: "BTC", XDG: "DOGE" }[b] ?? b, a > 0 && c > 0 && a / c < 1.005 ? (a + c) / 2 : Number(q.c[0]), t);
      }
      return 1;
    },
    coinbase: async (v) => { // uma moeda de cada vez, primeiro as que têm avisos à espera
      const com = new Set(this.niveis().map((x) => x.s)), vez = (s) => Math.max(this.p[s]?.t ?? 0, this.pausa[`c:${s}`] ?? 0) - (com.has(s) ? 60_000 : 0);
      const s = [...v].sort((a, b) => vez(a) - vez(b))[0];
      this.pausa[`c:${s}`] = Date.now();
      const r = await fetch(`${COINBASE}/products/${s}-USD/ticker`, { headers: { "user-agent": "HotAssets" }, signal: AbortSignal.timeout(4_000) });
      if (r.ok) this.poe(s, Number((await r.json()).price), Date.now());
      else if (r.status !== 404) throw new Error(`${r.status}`);
      return 1;
    },
  };

  /** Liga-se aos negócios das ações enquanto a bolsa está aberta, e troca a lista quando ela muda. */
  liga() {
    const quer = this.aberta() && this.env.FINNHUB ? this.acoes() : [];
    if (!quer.length) { if (this.ws) { try { this.ws.close(); } catch { /* já fechada */ } this.ws = null; } return; }
    if (this.ws && Date.now() - this.ligada > 14 * 60_000) { try { this.ws.close(); } catch { /* já fechada */ } this.ws = null; } // cada ligação segura o vigia até 15 minutos
    if (this.ws) {
      const w = this.ws, tem = new Set(quer);
      if (w.readyState !== 1) return;
      for (const s of quer) if (!this.segue.has(s)) w.send(JSON.stringify({ type: "subscribe", symbol: s }));
      for (const s of this.segue) if (!tem.has(s)) w.send(JSON.stringify({ type: "unsubscribe", symbol: s }));
      this.segue = tem;
      return;
    }
    if (Date.now() < (this.pausa.finnhub ?? 0)) return;
    this.segue = new Set();
    this.ligada = Date.now();
    try {
      const w = new WebSocket(`${this.env.FINNHUB_WS || "wss://ws.finnhub.io"}?token=${this.env.FINNHUB}`);
      this.ws = w;
      const cai = () => { if (this.ws === w) { this.ws = null; this.pausa.finnhub = Date.now() + 20_000; } };
      w.addEventListener("open", () => { if (this.ws === w) this.liga(); });
      w.addEventListener("close", cai);
      w.addEventListener("error", cai);
      w.addEventListener("message", (m) => {
        try {
          const x = JSON.parse(m.data);
          if (x.type !== "trade") return;
          const t = Date.now();
          for (const d of x.data ?? []) if (t - d.t < 60_000) this.poe(d.s, d.p, t);
        } catch { /* mensagem estragada */ }
      });
    } catch { this.pausa.finnhub = Date.now() + 60_000; }
  }

  /** Uma ação com avisos à espera e sem negócios há 40 segundos: pergunta-se o preço. No máximo uma por passo. */
  async reserva() {
    if (!this.aberta() || !this.env.FINNHUB) return 0;
    const t = Date.now(), com = [...new Set(this.niveis().map((x) => x.s))].filter((s) => !this.eCripto(s));
    const s = com.filter((x) => t - (this.p[x]?.t ?? 0) > 40_000 && t - (this.pausa[`q:${x}`] ?? 0) > 40_000)[0];
    if (!s || t - (this.pausa.q ?? 0) < 6_000) return 0;
    this.pausa.q = this.pausa[`q:${s}`] = t;
    try {
      const r = await fetch(`https://finnhub.io/api/v1/quote?symbol=${encodeURIComponent(s)}&token=${this.env.FINNHUB}`, { signal: AbortSignal.timeout(4_000) });
      const x = r.ok ? await r.json() : {};
      if (x.c && t - x.t * 1000 < 5 * 60_000) this.poe(s, x.c, Date.now());
    } catch { /* fica para a seguinte */ }
    return 1;
  }

  // ---------------------------------------------------------------- decidir se é hora de avisar
  nome(m) { return m.replace("{dia}", diaLisboa(Date.now())); }

  ve() {
    if (this.dono.on === false) return;
    const t = Date.now(), aberta = this.aberta(t), noite = horaLisboa(t) < 8, minhas = new Set((this.dono.niveis ?? []).filter((n) => COMPRA.test(n.m)).map((n) => n.s));
    for (const n of this.niveis()) { // as compras vêm da melhor nota para a pior
      const x = this.p[n.s], k = `${n.m}|${n.d}|${n.p}`;
      const vale = x && t - x.t < 90_000 && (this.eCripto(n.s) || aberta) && (!n.ate || t < n.ate) && !((n.compra || n.hot) && this.dono.hot === false)
        && !(n.hot && minhas.has(n.s)) // quem registou a compra já recebe o aviso dela, com o seu próprio preço de venda
        && !(n.compra && noite) // uma compra nova pode esperar pela manhã; vender, não
        && !(n.ref && Math.abs(x.p / n.ref - 1) > 0.35) // um salto destes é uma divisão de ações ou um erro da fonte
        && (n.d > 0 ? x.p >= n.p : x.p <= n.p) && !(n.piso && x.p < n.piso);
      if (!vale) { delete this.vistos[k]; continue; }
      const v = (this.vistos[k] ??= { de: t, t: x.t, n: 1 });
      if (x.t > v.t) { v.t = x.t; v.n += 1; }
      if (v.n < 2 || t - v.de < 1_500) continue; // um preço isolado pode ser um erro: tem de se confirmar
      const m = this.nome(n.m);
      if (n.analise) { // não é um aviso: é um preço que muda as contas todas, e quem as faz é a análise
        if (!this.marcas[m] && t > (this.pausa[m] ?? 0)) { // se acabou de correr, tenta-se outra vez daqui a um minuto
          this.pausa[m] = t + 60_000;
          this.ctx.waitUntil(this.analise(true).then((x) => x && this.marca(n.m)));
        }
        continue;
      }
      if (n.compra && n.nota <= (this.topo?.[n.cl] ?? 0)) continue; // só há uma n.º 1
      if (this.marcas[m] || this.aEnviar?.has(m) || t < (this.pausa[m] ?? 0)) continue;
      (this.aEnviar ??= new Set()).add(m);
      if (n.compra) (this.topo ??= {})[n.cl] = n.nota;
      const px = (s) => s.replace("{p}", num(x.p)).replace("{a}", num(x.p * (n.ka ?? 1))).replace("{l}", num(x.p * (n.kl ?? 1)));
      this.ctx.waitUntil((async () => {
        try {
          const foi = await this.avisa({ t: px(n.t), x: px(n.x), u: n.u, prio: n.prio });
          if (foi && n.compra) (this.topo ??= {})[n.cl] = n.nota;
          if (foi) await this.marca(n.m); else this.pausa[m] = Date.now() + 60_000;
          if (n.compra) await this.analise(true);
        } finally { this.aEnviar.delete(m); }
      })());
    }
  }

  async marca(m) { this.marcas[this.nome(m)] = Date.now(); await this.ctx.storage.put("marcas", this.marcas); }

  arruma() {
    const t = Date.now(), n = Object.keys(this.marcas).length, ids = new Set((this.dono.niveis ?? []).map((x) => x.m));
    for (const [m, q] of Object.entries(this.marcas)) if (t - q > 3 * DIA && !ids.has(m)) delete this.marcas[m];
    if (Object.keys(this.marcas).length !== n) this.ctx.storage.put("marcas", this.marcas);
    for (const [k, v] of Object.entries(this.pausa)) if (t - v > DIA) delete this.pausa[k];
  }

  telemoveis() { return (this.dono.push?.subs ?? []).filter((q) => !this.mortos.includes(q.endpoint)); }

  async avisa(a, so = null) {
    const c = this.dono.push;
    if (!c?.priv) return false;
    const r = await Promise.all((so ? [so] : this.telemoveis()).map(async (q) => {
      try {
        const x = await fetch(q.endpoint, {
          method: "POST", signal: AbortSignal.timeout(12_000), body: await cifra(q, JSON.stringify({ t: a.t, x: a.x, u: a.u ? `#${a.u}` : null })),
          headers: { authorization: await vapid(c.priv, c.pub, q.endpoint, this.dono.pagina || "https://github.com"), "content-encoding": "aes128gcm", "content-type": "application/octet-stream", ttl: "14400", urgency: (a.prio ?? 4) >= 4 ? "high" : "normal" },
        });
        if (x.status === 404 || x.status === 410) { this.mortos = [...this.mortos, q.endpoint].slice(-20); await this.ctx.storage.put("mortos", this.mortos); }
        return x.ok;
      } catch { return false; }
    }));
    return r.some(Boolean);
  }

  // ---------------------------------------------------------------- a análise, no GitHub
  /** O horário do GitHub atrasa-se. Se a análise não dá sinal há 10 minutos (15 com a bolsa fechada), acorda-se. */
  async analise(ja = false) {
    if (!this.env.GH_TOKEN || !this.env.GH_REPO) return 0;
    const t = Date.now(), perto = this.aberta(t) || this.aberta(t + 45 * 60_000);
    if (t - this.pedido < (ja ? 4 : 7) * 60_000 || t - this.volta < (ja ? 3 : perto ? 10 : 15) * 60_000) return 0;
    this.pedido = t;
    await this.ctx.storage.put("pedido", t);
    try {
      const r = await fetch(`${this.env.GH_API || "https://api.github.com"}/repos/${this.env.GH_REPO}/actions/workflows/vigia.yml/dispatches`, {
        method: "POST", signal: AbortSignal.timeout(8_000), body: JSON.stringify({ ref: this.env.GH_RAMO || "main" }),
        headers: { authorization: `Bearer ${this.env.GH_TOKEN}`, accept: "application/vnd.github+json", "user-agent": "HotAssets", "content-type": "application/json" },
      });
      this.erroGh = r.ok ? null : r.status;
    } catch { this.erroGh = "sem resposta"; }
    return 1;
  }

  // ---------------------------------------------------------------- os preços ao vivo na página
  publicos() { return [...Object.keys(this.mercado.cripto ?? {}), ...(this.mercado.acoes ?? [])]; } // nunca o que é só do dono
  // ---------------------------------------------------------------- o dono, no telemóvel
  /** Só a página dele, e só depois de entrar. A palavra-passe nunca chega aqui: chega metade do que se tira dela. */
  async doDono(r, rota) {
    let casa = null;
    try { casa = new URL(this.dono.pagina).origin; } catch { /* ainda sem página */ }
    if (!casa || r.headers.get("origin") !== casa) return resposta({ erro: "não" }, 403);
    const cab = { "access-control-allow-origin": casa, vary: "origin", "access-control-allow-methods": "GET, POST, PUT", "access-control-allow-headers": "authorization, content-type", "access-control-max-age": "86400" };
    if (r.method === "OPTIONS") return new Response(null, { status: 204, headers: cab });
    if (!this.cofre) return resposta({ erro: "sem entrada" }, 404, cab);
    if (rota === "/sal") return resposta({ sal: this.cofre.sal, voltas: this.cofre.voltas }, 200, cab);
    let b = {};
    if (r.method !== "GET") try { b = await r.json(); } catch { return resposta({ erro: "não" }, 400, cab); }
    if (rota === "/entrar") return this.entra(b, r.headers.get("cf-connecting-ip") ?? "", cab);
    const h = await marcaDe((r.headers.get("authorization") ?? "").replace(/^Bearer /, "")), s = Object.hasOwn(this.sessoes, h) ? this.sessoes[h] : null;
    if (!s) return resposta({ erro: "entra outra vez" }, 401, cab);
    if (rota === "/sair") { delete this.sessoes[h]; await this.ctx.storage.put("sessoes", this.sessoes); return resposta({ ok: true }, 200, cab); }
    if (rota === "/eu") return resposta({ livro: this.livro, carteira: (await this.ctx.storage.get("carteira")) ?? null }, 200, cab);
    if (rota === "/livro") return r.method === "PUT" ? this.gravaLivro(b, cab, true) : resposta({ erro: "não" }, 405, cab);
    return this.telemovel(b, cab); // "/telemovel"
  }

  async entra(b, ip, cab) {
    const t = Date.now(), quem = await marcaDe("ip:" + ip);
    this.erradas = this.erradas.filter((f) => t - f.t < 3_600_000);
    const minhas = this.erradas.filter((f) => f.q === quem && t - f.t < 900_000);
    if (minhas.length >= 8 || this.erradas.length >= 40) return resposta({ erro: "muitas tentativas", espera: Math.ceil((minhas.length >= 8 ? 900_000 - (t - minhas[0].t) : 3_600_000 - (t - this.erradas[0].t)) / 60_000) }, 429, cab);
    if (!igual(await marcaDe(de64s(b.a)), this.cofre.prova)) {
      this.erradas.push({ q: quem, t }); await this.ctx.storage.put("erradas", this.erradas);
      return resposta({ erro: "errada", restam: Math.max(0, 7 - minhas.length) }, 401, cab);
    }
    const ficha = b64(crypto.getRandomValues(new Uint8Array(32))), v = Object.entries({ ...this.sessoes, [await marcaDe(ficha)]: { n: String(b.n ?? "Telemóvel").slice(0, 30), em: t } });
    this.sessoes = Object.fromEntries(v.sort((x, y) => y[1].em - x[1].em).slice(0, 12));
    this.erradas = this.erradas.filter((f) => f.q !== quem);
    await this.ctx.storage.put({ sessoes: this.sessoes, erradas: this.erradas });
    return resposta({ ficha, k: this.cofre.k }, 200, cab);
  }

  /** Quem grava diz que versão está a gravar. Se já houver uma igual ou mais nova, recebe-a e junta primeiro. */
  async gravaLivro(b, cab, telemovel = false) {
    if (!Number.isInteger(b.v) || typeof b.c !== "string" || !/^[A-Za-z0-9+/=]{20,300000}$/.test(b.c)) return resposta({ erro: "não" }, 400, cab);
    if (b.v !== (this.livro?.v ?? 0) + 1) return resposta({ erro: "outra versão", livro: this.livro }, 409, cab);
    this.livro = { v: b.v, c: b.c, em: Date.now() };
    await this.ctx.storage.put("livro", this.livro);
    if (telemovel) { // os preços de venda das compras passam a ser vigiados já, sem esperar pelo Mac
      const n = (Array.isArray(b.niveis) ? b.niveis : []).filter((x) => x && COMPRA.test(x.m) && x.p > 0 && (x.d === 1 || x.d === -1) && /^[A-Z0-9.-]{1,15}$/.test(x.s)).slice(0, 200)
        .map((x) => ({ m: x.m, s: x.s, d: x.d, p: Number(x.p), ref: Number(x.ref) || null, t: String(x.t).slice(0, 120), x: String(x.x).slice(0, 300), u: `/analisar/${x.s}`, prio: 5 }));
      await this.mudou(n);
      const mc = this.mercado.cripto ?? {}, sy = [...new Set(n.map((x) => x.s))];
      this.dono = { ...this.dono, niveis: [...(this.dono.niveis ?? []).filter((x) => !COMPRA.test(x.m)), ...n], cripto: { ...(this.dono.cripto ?? {}), ...Object.fromEntries(sy.filter((s) => mc[s]).map((s) => [s, mc[s]])) }, acoes: [...new Set([...(this.dono.acoes ?? []), ...sy.filter((s) => !mc[s] && !this.dono.cripto?.[s])])] };
      await this.ctx.storage.put("dono", this.dono);
      this.contas = Date.now(); // a análise refaz as contas da carteira assim que puder
      await this.acorda();
      this.ctx.waitUntil(this.analise(true));
    }
    return resposta({ ok: true, v: this.livro.v }, 200, cab);
  }

  /** Se o preço de venda de uma compra mudou, o aviso antigo já não conta: volta a avisar no preço novo. */
  async mudou(niveis) {
    const antes = new Map((this.dono.niveis ?? []).map((x) => [x.m, x.p])), v = (niveis ?? []).filter((x) => COMPRA.test(x.m) && antes.has(x.m) && Math.abs(antes.get(x.m) / x.p - 1) > 1e-6 && this.marcas[x.m]);
    for (const x of v) delete this.marcas[x.m];
    if (v.length) await this.ctx.storage.put("marcas", this.marcas);
  }

  async telemovel(b, cab) {
    const q = b.s, p = this.dono.push;
    if (!p?.priv) return resposta({ erro: "sem chaves" }, 409, cab);
    if (!PUSH.test(q?.endpoint ?? "") && !(this.env.PUSH_TESTE && String(q?.endpoint).startsWith(this.env.PUSH_TESTE)) || !/^[A-Za-z0-9_-]{80,100}$/.test(q.keys?.p256dh ?? "") || !/^[A-Za-z0-9_-]{16,40}$/.test(q.keys?.auth ?? "")) return resposta({ erro: "não" }, 400, cab);
    const n = { endpoint: q.endpoint, p256dh: q.keys.p256dh, auth: q.keys.auth, nome: String(b.n ?? "Telemóvel").slice(0, 30), em: new Date().toISOString() }, fora = (v) => v.filter((x) => x.endpoint !== n.endpoint);
    this.novos = [...fora(this.novos), n].slice(-6);
    this.mortos = this.mortos.filter((x) => x !== n.endpoint);
    this.dono = { ...this.dono, on: true, push: { ...p, subs: [...fora(p.subs ?? []), n].slice(-6) } };
    await this.ctx.storage.put({ dono: this.dono, novos: this.novos, mortos: this.mortos });
    const foi = await this.avisa({ t: "Avisos ligados", x: "É aqui que te digo quando comprar e quando vender.", u: "/", prio: 4 }, n);
    return resposta({ ok: true, foi }, 200, cab);
  }

  // ---------------------------------------------------------------- ligar um telemóvel
  /** O telemóvel deixa aqui o endereço dele, já cifrado para o Mac, que o vem buscar e confere o código. O vigia não o consegue ler. */
  async entrega(r) {
    let casa = null;
    try { casa = new URL(this.dono.pagina).origin; } catch { /* ainda sem página */ }
    if (!casa || r.headers.get("origin") !== casa) return resposta({ erro: "não" }, 403);
    const cab = { "access-control-allow-origin": casa, "content-type": "application/json" }, m = await r.text();
    if (!/^[A-Za-z0-9_-]{100,3000}$/.test(m)) return new Response('{"erro":"não"}', { status: 400, headers: cab });
    await this.ctx.storage.put("caixa", [...(await this.caixa()), { m, t: Date.now() }].slice(-20));
    return new Response('{"ok":true}', { headers: cab });
  }
  async caixa() { return ((await this.ctx.storage.get("caixa")) ?? []).filter((x) => Date.now() - x.t < 15 * 60_000); }

  async pagina(r) {
    if (r.headers.get("upgrade") !== "websocket") return resposta({ erro: "não existe" }, 404);
    let casa = null;
    try { casa = new URL(this.dono.pagina).origin; } catch { /* ainda sem página */ }
    const mac = await certa(r, this.env); // a app do Mac, com a chave, recebe também os preços das compras do dono
    if (!mac && (!casa || r.headers.get("origin") !== casa)) return resposta({ erro: "não" }, 403);
    if (this.ctx.getWebSockets().length >= MAX_PAGINAS) return resposta({ erro: "cheio" }, 503);
    const [a, b] = Object.values(new WebSocketPair());
    this.ctx.acceptWebSocket(b, [mac ? "mac" : "pagina"]);
    b.send(JSON.stringify(this.ver(mac ? Object.keys(this.p) : this.publicos())));
    this.ctx.waitUntil(this.acorda());
    return new Response(null, { status: 101, webSocket: a });
  }
  /** `p`: moedas; `a`: ações, só com a bolsa aberta e com negócios a chegar há menos de 2 minutos. */
  ver(v) {
    const t = Date.now(), tem = v.filter((s) => this.p[s] && t - this.p[s].t < 10 * 60_000), de = (f) => Object.fromEntries(tem.filter(f).map((s) => [s, this.p[s].p]));
    const bolsa = this.aberta(t) && t - Math.max(0, ...Object.keys(this.p).filter((s) => !this.eCripto(s)).map((s) => this.p[s].t)) < 120_000;
    return { em: t, bolsa: this.aberta(t), acoes: bolsa, p: de((s) => this.eCripto(s)), a: bolsa ? de((s) => !this.eCripto(s)) : {} };
  }
  mostra() {
    const w = this.ctx.getWebSockets();
    if (!w.length) return;
    const pub = new Set(this.publicos()), m = Object.keys(this.p).filter((s) => this.antes[s] !== this.p[s].p);
    for (const s of m) this.antes[s] = this.p[s].p;
    const x = { pagina: JSON.stringify(this.ver(m.filter((s) => pub.has(s)))), mac: JSON.stringify(this.ver(m)) };
    for (const c of w) try { c.send(x[this.ctx.getTags(c)[0]]); } catch { /* fechou */ }
  }
  webSocketMessage() {}
  webSocketClose(w) { try { w.close(); } catch { /* já fechada */ } }
}

const de64s = (s) => { try { return de64(String(s ?? "")); } catch { return new Uint8Array(); } };
async function marcaDe(x) { return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", typeof x === "string" ? te.encode(x) : x)), (b) => b.toString(16).padStart(2, "0")).join(""); }
function igual(a, b) { let d = a.length ^ String(b).length; for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ String(b).charCodeAt(i % String(b).length); return d === 0; }

const casa = (env) => env.VIGIA.get(env.VIGIA.idFromName("um"), { locationHint: "weur" });
async function certa(r, env) { // comparação de tempo constante
  const h = async (x) => new Uint8Array(await crypto.subtle.digest("SHA-256", te.encode(x)));
  const [a, b] = await Promise.all([h(r.headers.get("authorization") ?? ""), h(`Bearer ${env.CHAVE}`)]);
  return !!env.CHAVE && a.reduce((s, x, i) => s | (x ^ b[i]), 0) === 0;
}

export default {
  async fetch(r, env) {
    const u = new URL(r.url);
    if (u.pathname === "/ao-vivo" && r.method === "GET") return casa(env).fetch(r);
    if (u.pathname === "/entrega" && r.method === "POST") return Number(r.headers.get("content-length") ?? 9999) > 3000 ? resposta({ erro: "grande de mais" }, 413) : casa(env).fetch(r);
    const mac = await certa(r, env);
    if (DO_DONO.includes(u.pathname) && !mac) { // a página do telemóvel: quem é, vê-se lá dentro
      if (!["GET", "POST", "PUT", "OPTIONS"].includes(r.method) || Number(r.headers.get("content-length") ?? 0) > 400_000) return resposta({ erro: "não" }, 413);
      const q = new Request(r); q.headers.delete("x-ha-chave");
      return casa(env).fetch(q);
    }
    if (!["/dono", "/mercado", "/avisa", "/estado", "/entregas", "/cofre", "/guardado", "/livro", "/carteira"].includes(u.pathname) || !mac) return resposta({ erro: "não existe" }, 404);
    if (Number(r.headers.get("content-length") ?? 0) > 1_500_000) return resposta({ erro: "grande de mais" }, 413);
    const q = new Request(r); q.headers.set("x-ha-chave", "1"); // já se confirmou a chave do Mac
    return casa(env).fetch(q);
  },
  async scheduled(_e, env) { await casa(env).fetch("https://vigia/acorda"); },
};
