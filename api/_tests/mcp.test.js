// node --test "api/_tests/*.test.js"  (after `uv run visvarupa compile`; reads web/public/data, no network)
// Drives the real /api/mcp handler with Web Requests: protocol, all six tools, diacritic-free queries, error handling.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { before, describe, test } from "node:test";

const DATA = fileURLToPath(new URL("../../web/public/data", import.meta.url));
process.env.VISVARUPA_DATA_DIR ??= DATA;
const { getCanon } = await import("../_lib/data.js");
const { handleMcp } = await import("../_lib/mcp.js");
const { parseLocus, fold } = await import("../_lib/canon.js");

const SITE = "https://visvarupa.vercel.app";
const HAVE_DATA = existsSync(`${process.env.VISVARUPA_DATA_DIR}/api-index.json`);

let seq = 0;
async function rpc(method, params, { accept = "application/json, text/event-stream" } = {}) {
  const res = await handleMcp(new Request("http://localhost/api/mcp", {
    method: "POST", headers: { "content-type": "application/json", accept },
    body: JSON.stringify({ jsonrpc: "2.0", id: ++seq, method, ...(params ? { params } : {}) }),
  }), getCanon);
  return { status: res.status, body: res.status === 202 ? null : await res.json(), headers: res.headers };
}
async function call(name, args) {
  const { body } = await rpc("tools/call", { name, arguments: args });
  assert.ok(body.result, `tools/call ${name} returned ${JSON.stringify(body.error)}`);
  return body.result;
}
const isLocus = (l) => !!parseLocus(l);

describe("/api/mcp", { skip: !HAVE_DATA && "run `uv run visvarupa compile` first" }, () => {
  before(async () => { await getCanon(); });

  test("initialize negotiates the protocol and declares tools + resources", async () => {
    const { body } = await rpc("initialize", { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "test", version: "1" } });
    assert.equal(body.result.protocolVersion, "2025-06-18");
    assert.equal(body.result.serverInfo.name, "visvarupa");
    assert.ok(body.result.capabilities.tools && body.result.capabilities.resources);
    const old = await rpc("initialize", { protocolVersion: "1999-01-01", capabilities: {} });
    assert.ok(old.body.result.protocolVersion.startsWith("20"));
  });

  test("notifications get 202 Accepted with no body; ping answers", async () => {
    const res = await handleMcp(new Request("http://localhost/api/mcp", {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
    }), getCanon);
    assert.equal(res.status, 202);
    assert.deepEqual((await rpc("ping")).body.result, {});
  });

  test("tools/list exposes exactly the six grounded tools with schemas", async () => {
    const { body } = await rpc("tools/list");
    const names = body.result.tools.map((t) => t.name).sort();
    assert.deepEqual(names, ["compare_concept", "find_sutra_path", "get_entity_network", "get_verse", "search_canon", "trace_karma_chain"]);
    for (const t of body.result.tools) {
      assert.equal(t.inputSchema.type, "object");
      assert.ok(t.inputSchema.required.length >= 1);
      assert.equal(t.annotations.readOnlyHint, true);
    }
  });

  test("search_canon is diacritic-insensitive (krishna, bhishma, sakti, Devanāgarī)", async () => {
    for (const [q, label] of [["krishna", "Kṛṣṇa"], ["bhishma", "Bhīṣma"], ["sakti", "Śakti"], ["shakti", "Śakti"], ["माया", "Māyā"]]) {
      const r = await call("search_canon", { query: q, limit: 5 });
      assert.equal(r.isError, false);
      const top = r.structuredContent.results[0];
      assert.equal(fold(top.label), fold(label), `${q} → ${top.label}`);
      assert.ok(top.url.startsWith(SITE), top.url);
      assert.match(r.content[0].text, /visvarupa\.vercel\.app/);
    }
    const scoped = await call("search_canon", { query: "arjuna", text: "ramayana", limit: 3 });
    assert.ok(scoped.structuredContent.results.every((x) => x.type !== "entity" || x.text === "Vālmīki Rāmāyaṇa"));
    const chains = await call("search_canon", { query: "Karna curse", kind: "chain" });
    assert.ok(chains.structuredContent.results.length > 0 && chains.structuredContent.results.every((x) => x.type === "chain"));
  });

  test("get_verse bg:2.19: Sanskrit, speaker, the Mahābhārata parallel, Swarupananda's verse + Ganguli's section, deep link", async () => {
    const r = await call("get_verse", { locus: "bg:2.19" });
    const d = r.structuredContent;
    assert.equal(r.isError, false);
    assert.equal(d.locus, "bg:2.19");
    assert.match(d.sanskrit.devanagari, /[ऀ-ॿ]/);
    assert.ok(d.sanskrit.iast.length > 10);
    assert.ok(d.parallels.some((p) => p.other === "mbh:6.24.19"), "parallel mbh:6.24.19");
    assert.equal(d.english.translator, "Swami Swarupananda");
    assert.equal(d.english.alignment, "verse");
    assert.equal(d.english.kind, "translation");
    assert.match(d.english.licence ?? "", /public domain/i);
    assert.equal(d.english_section?.translator, "K. M. Ganguli", "Ganguli's Bhīṣmaparvan section is kept beside it");
    assert.equal(d.english_section?.alignment, "section");
    assert.ok(d.speaker?.speaker);
    assert.equal(d.url, `${SITE}/explore/bhagavad-gita/read/2?v=bg:2.19`);
    assert.ok(d.linked_entities.length > 0 && d.linked_entities.every((e) => e.id && e.url.startsWith(SITE)));
  });

  test("get_verse ys:1.2 carries Vivekananda's verse-aligned English", async () => {
    const d = (await call("get_verse", { locus: "ys:1.2" })).structuredContent;
    assert.equal(d.english.alignment, "verse");
    assert.ok(d.english.text.length > 10);
    assert.ok(d.sanskrit.devanagari && d.sanskrit.iast);
  });

  test("get_verse: Devanāgarī + IAST + attributed English across the nine Sacred Texts", async () => {
    const want = {
      "rv:1.1.1": "study", "yv:1.1": "study", "ks:ph.1": "study", "bg:2.19": "Swami Swarupananda",
      "up:katha.1.2.18": "study", "ag:1.3": "study", "dm:5.37": "study", "ys:1.2": "Swami Vivekananda",
    };
    for (const [locus, by] of Object.entries(want)) {
      const r = await call("get_verse", { locus });
      const d = r.structuredContent;
      assert.equal(r.isError, false, locus);
      assert.match(d.sanskrit?.devanagari ?? "", /[ऀ-ॿ]/, `${locus} Devanāgarī`);
      assert.match(d.sanskrit?.iast ?? "", /[a-zāīūṛṃḥṅñṭḍṇśṣ]{3}/, `${locus} IAST`);
      assert.ok(d.english?.text?.length > 10, `${locus} English`);
      assert.equal(d.english.alignment, "verse", locus);
      assert.ok(d.english.licence, `${locus} licence`);
      if (by === "study") {
        assert.equal(d.english.kind, "study", locus);
        assert.equal(d.english.translator, "Study rendering · Viśvarūpa", locus);
        assert.equal(d.english.status, "review", locus);
        assert.match(d.english.licence, /CC BY 4\.0/, locus);
        assert.match(r.content[0].text, /Study rendering · Viśvarūpa/, `${locus} markdown label`);
      } else {
        assert.equal(d.english.kind, "translation", locus);
        assert.equal(d.english.translator, by, locus);
      }
    }
  });

  test("get_verse on the BORI Mahābhārata cites by address, never reproduces the text", async () => {
    const d = (await call("get_verse", { locus: "mbh:6.24.47" })).structuredContent;
    assert.equal(d.sanskrit, null);
    assert.match(d.sanskrit_note, /not redistributable|cited by address/);
    assert.ok(d.english && d.english.translator === "K. M. Ganguli");
  });

  test("get_verse rejects invalid loci cleanly (isError, hints, no throw)", async () => {
    for (const bad of ["bg:2.999", "bg:99.1", "zz:1.1", "hello", "bg:2", "bg:2.0"]) {
      const r = await call("get_verse", { locus: bad });
      assert.equal(r.isError, true, bad);
      assert.ok(r.content[0].text.length > 10 && r.structuredContent.error, bad);
    }
    const missing = await call("get_verse", {});
    assert.equal(missing.isError, true);
  });

  test("get_entity_network: profile, verse-cited connections, hub, homonym notes", async () => {
    const d = (await call("get_entity_network", { entity_id: "bhishma", limit: 12 })).structuredContent;
    assert.equal(d.id, "mbh:person/bhishma");
    assert.ok(d.first_cited && isLocus(d.first_cited.locus));
    assert.ok(d.connections.length >= 5);
    for (const c of d.connections) assert.ok(c.locus === null || isLocus(c.locus), c.locus);
    assert.ok(d.connections.filter((c) => c.locus).length >= 5);
    assert.ok(d.hub && d.hub.members.length >= 2);
    const sita = (await call("get_entity_network", { entity_id: "ram:person/sita" })).structuredContent;
    const vedic = sita.homonyms.find((h) => h.id === "veda:person/sita");
    assert.ok(vedic, "the Vedic Sītā is listed as a namesake");
    assert.equal(vedic.relation, "different-figure");
    assert.match(vedic.note, /Furrow/);
  });

  test("compare_concept Śakti / sakti / Māyā: every attesting text, verse-cited", async () => {
    for (const q of ["Śakti", "sakti"]) {
      const d = (await call("compare_concept", { concept: q })).structuredContent;
      assert.equal(fold(d.hub.label), "sakti");
      assert.ok(d.appearances.length >= 2);
      for (const a of d.appearances) assert.ok(isLocus(a.locus), a.locus);
    }
    // the hub's Devanāgarī headword: attested forms only when they transliterate back to the label, else the label's
    // own deterministic transliteration (never a compound such as शक्तितत्त्व or a joined pair such as ऋत धर्म)
    const dev = Object.fromEntries((await getCanon()).hubs.map((h) => [h.id, h.dev]));
    assert.equal(dev["canon:concept/shakti"], "शक्ति");
    assert.equal(dev["canon:concept/maya"], "माया");
    assert.equal(dev["canon:concept/rita"], "ऋत");
    const maya = (await call("compare_concept", { concept: "maya" })).structuredContent;
    assert.ok(new Set(maya.appearances.map((a) => a.text_id)).size >= 5);
    assert.ok(maya.appearances.some((a) => a.verse?.devanagari), "Sanskrit for a text with passages");
    const none = await call("compare_concept", { concept: "qwertyuiop" });
    assert.equal(none.isError, true);
  });

  test("trace_karma_chain by words and by id: ordered hops, each verse-cited", async () => {
    const d = (await call("trace_karma_chain", { query_or_id: "Karna curse" })).structuredContent;
    assert.ok(d.hops.length >= 2);
    for (const h of d.hops) assert.ok(isLocus(h.locus), h.locus);
    assert.equal(d.steps.length, d.hops.length + 1);
    const byId = (await call("trace_karma_chain", { query_or_id: "mbh:chain-001" })).structuredContent;
    assert.equal(byId.id, "mbh:chain-001");
    assert.ok(byId.url.includes("tab=chains"));
  });

  test("find_sutra_path joins two figures across texts in < 50 ms, every hop cited", async () => {
    const named = (await call("find_sutra_path", { from: "bhishma", to: "Naciketas" })).structuredContent;
    assert.ok(named.hops.length >= 2, "a multi-hop path");
    assert.ok(named.ms < 50, `${named.ms} ms`);
    for (const h of named.hops) assert.ok(h.locus && isLocus(h.locus), JSON.stringify(h));
    // entity to entity in two different Sacred Texts (ids from search_canon, as an agent would chain the tools)
    const kathaNaciketas = (await call("search_canon", { query: "Naciketas", text: "upanishads", kind: "person", limit: 1 })).structuredContent.results[0];
    assert.ok(kathaNaciketas?.id.startsWith("upan:"), JSON.stringify(kathaNaciketas));
    const d = (await call("find_sutra_path", { from: "mbh:person/bhishma", to: kathaNaciketas.id })).structuredContent;
    assert.equal(d.from.id, "mbh:person/bhishma");
    assert.equal(d.to.id, kathaNaciketas.id);
    assert.ok(d.ms < 50, `${d.ms} ms`);
    for (const h of d.hops) assert.ok(h.locus && isLocus(h.locus), JSON.stringify(h));
    assert.ok(d.hops.some((h) => h.cross_text), "crosses texts");
    assert.ok(d.texts.length >= 2, d.texts.join());
    const t0 = performance.now();
    for (const [a, b] of [["krishna", "Indra"], ["Sita", "Janaka"], ["Arjuna", "Shiva"], ["sakti", "maya"]]) {
      const p = (await call("find_sutra_path", { from: a, to: b })).structuredContent;
      assert.ok(p.hops.length >= 1, `${a} → ${b}`);
    }
    assert.ok(performance.now() - t0 < 1000);
    const bad = await call("find_sutra_path", { from: "qwertyuiop", to: "bhishma" });
    assert.equal(bad.isError, true);
  });

  test("doctrinal resonances surface in get_verse, compare_concept and find_sutra_path, every hop cited", async () => {
    const v = (await call("get_verse", { locus: "ys:1.2" })).structuredContent;
    const r = v.parallels.find((x) => x.predicate === "RESONATES_WITH" && x.other === "bg:6.20");
    assert.ok(r, "ys:1.2 resonates with bg:6.20–23");
    assert.equal(r.kind, "doctrinal_resonance");
    assert.equal(r.other_to, "bg:6.23");
    assert.ok(r.why.length > 40 && r.status === "review");
    // a verse inside a resonating range finds it too (bg:6.21 ⊂ bg:6.20–23)
    const inner = (await call("get_verse", { locus: "bg:6.21" })).structuredContent;
    assert.ok(inner.parallels.some((x) => x.predicate === "RESONATES_WITH" && x.via_range));
    const maya = (await call("compare_concept", { concept: "maya" })).structuredContent;
    assert.ok(maya.resonances.length >= 2);
    for (const x of maya.resonances) {
      assert.equal(x.relation, "doctrinal_resonance");
      assert.ok(isLocus(x.a.locus) && isLocus(x.b.locus) && x.why);
      assert.ok(Object.keys(x.quotes).length >= 1, "a resonance carries its verses' own words");
    }
    assert.ok(maya.hub.concept_url.endsWith("/concepts/maya"));
    const t0 = performance.now();
    const p = (await call("find_sutra_path", { from: "yoga:concept/ishvara", to: "ram:person/ravana" })).structuredContent;
    assert.ok(performance.now() - t0 < 200);
    const hop = p.hops.find((h) => h.bridge === "doctrinal-resonance");
    assert.ok(hop, "the path walks a doctrinal resonance");
    assert.ok(hop.resonance?.why && isLocus(hop.locus));
    for (const h of p.hops) assert.ok(isLocus(h.locus) && h.bridge, JSON.stringify(h));
  });

  test("the five Sūtra Path presets resolve to short verse-cited paths across texts", async () => {
    const { readFile } = await import("node:fs/promises");
    const src = await readFile(new URL("../../web/src/lib/presets.ts", import.meta.url), "utf-8");
    const presets = [...src.matchAll(/from: "([^"]+)", to: "([^"]+)"/g)].map((m) => [m[1], m[2]]);
    assert.ok(presets.length >= 5);
    for (const [from, to] of presets) {
      const d = (await call("find_sutra_path", { from, to })).structuredContent;
      assert.ok(d.hops.length >= 2 && d.hops.length <= 10, `${from} → ${to}: ${d.hops.length} hops`);
      assert.ok(d.ms < 50, `${from} → ${to}: ${d.ms} ms`);
      assert.ok(d.texts.length >= 2, `${from} → ${to} crosses texts`);
      for (const h of d.hops) assert.ok(isLocus(h.locus), `${from} → ${to}: ${JSON.stringify(h)}`);
    }
  });

  test("protocol errors: unknown tool, unknown method, parse error, empty batch", async () => {
    assert.equal((await rpc("tools/call", { name: "nope", arguments: {} })).body.error.code, -32602);
    assert.equal((await rpc("no/such/method")).body.error.code, -32601);
    const parse = await handleMcp(new Request("http://localhost/api/mcp", { method: "POST", body: "{not json" }), getCanon);
    assert.equal(parse.status, 400);
    assert.equal((await parse.json()).error.code, -32700);
    const batch = await handleMcp(new Request("http://localhost/api/mcp", { method: "POST", body: "[]" }), getCanon);
    assert.equal(batch.status, 400);
  });

  test("GET is discovery JSON, an SSE GET is 405, OPTIONS is a CORS preflight", async () => {
    const g = await handleMcp(new Request("http://localhost/api/mcp", { headers: { accept: "application/json" } }), getCanon);
    assert.equal(g.status, 200);
    const d = await g.json();
    assert.equal(d.status, "ok");
    assert.equal(d.tools.length, 6);
    assert.equal(d.canon.texts, 10);
    const sse = await handleMcp(new Request("http://localhost/api/mcp", { headers: { accept: "text/event-stream" } }), getCanon);
    assert.equal(sse.status, 405);
    const o = await handleMcp(new Request("http://localhost/api/mcp", { method: "OPTIONS" }), getCanon);
    assert.equal(o.status, 204);
    assert.equal(o.headers.get("access-control-allow-origin"), "*");
  });

  test("a client accepting only text/event-stream gets one SSE message event", async () => {
    const res = await handleMcp(new Request("http://localhost/api/mcp", {
      method: "POST", headers: { "content-type": "application/json", accept: "text/event-stream" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 7, method: "ping" }),
    }), getCanon);
    assert.equal(res.headers.get("content-type"), "text/event-stream");
    assert.match(await res.text(), /^event: message\ndata: \{"jsonrpc":"2.0","id":7,"result":\{\}\}\n\n$/);
  });

  test("resources: list, read the canon overview and a verse template", async () => {
    const list = (await rpc("resources/list")).body.result.resources;
    assert.ok(list.some((r) => r.uri === "visvarupa://canon"));
    const canon = (await rpc("resources/read", { uri: "visvarupa://canon" })).body.result.contents[0];
    assert.match(canon.text, /\d[\d,]* verses · \d[\d,]* entities/);
    const verse = (await rpc("resources/read", { uri: "visvarupa://verse/bg:2.47" })).body.result.contents[0];
    assert.match(verse.text, /bg:2\.47/);
    assert.equal((await rpc("resources/read", { uri: "visvarupa://nope" })).body.error.code, -32002);
  });
});
