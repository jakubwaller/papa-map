// The App Store Connect API, as far as signing on a runner needs it. No Xcode
// account, no fastlane, no dependency: Node's own crypto signs the token and
// fetch does the rest. Called by .github/workflows/app-build.yml.
//
//   node ios/asc.mjs ids                  register the two bundle ids, App Groups on
//   node ios/asc.mjs cert <csr> <out.cer> one distribution certificate from a CSR (once a year)
//   node ios/asc.mjs profiles <dir>       fresh App Store profiles for both bundle ids
//   node ios/asc.mjs beta-text pull                                   print what's live in TestFlight
//   node ios/asc.mjs beta-text push --build <n>                      testflight/what-to-test.*.txt → that build
//   node ios/asc.mjs beta-text distribute --build <n> --group <name> add to a beta group, submit for review
//   node ios/asc.mjs listings pull                                    print the App Store listing texts, every locale
//   node ios/asc.mjs listings push                                    listings/*.json → the version being prepared
//   node ios/asc.mjs live-tags [--push]                               tag the commit of each live App Store version (dry run without --push)
//
// Reads ASC_ISSUER_ID, ASC_KEY_ID and ASC_API_KEY_P8 (the key's text) from the
// environment — the repository secrets of the same names.
//
// What the API cannot do, and nobody can script with a key: create the App
// Group `group.de.papamap.app` and tick it on both App IDs. That is a one-time
// visit to developer.apple.com (Identifiers); `profiles` says so when it is missing
// from the profile it was handed.
import { createPrivateKey, sign } from "node:crypto";
import { readFileSync, writeFileSync, mkdirSync, readdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { liveTags } from "../live-tags.mjs";
import { ASC_LOCALES, listingsDir, readListings, ascAppInfoAttributes, ascVersionAttributes, same } from "../listings.mjs";

const API = "https://api.appstoreconnect.apple.com/v1";

export const BUNDLE_IDS = [
  { identifier: "de.papamap.app", name: "PapaMap" },
  { identifier: "de.papamap.app.widget", name: "PapaMap Widget" },
];
// The name the Xcode project's Release configuration asks for
// (PROVISIONING_PROFILE_SPECIFIER) and the export options repeat.
export const profileName = (identifier) => `PapaMap CI ${identifier}`;

const b64url = (buf) => Buffer.from(buf).toString("base64url");

// ES256 over header.payload, raw r||s (ieee-p1363) as JWS wants it, not DER.
// Apple caps the lifetime at 20 minutes; ten is plenty for one command.
export function token({ issuer, keyId, p8 }, now = Math.floor(Date.now() / 1000)) {
  const head = b64url(JSON.stringify({ alg: "ES256", kid: keyId, typ: "JWT" }));
  const body = b64url(JSON.stringify({ iss: issuer, iat: now, exp: now + 600, aud: "appstoreconnect-v1" }));
  const sig = sign("sha256", Buffer.from(`${head}.${body}`),
                   { key: createPrivateKey(p8), dsaEncoding: "ieee-p1363" });
  return `${head}.${body}.${b64url(sig)}`;
}

function credentials() {
  const { ASC_ISSUER_ID: issuer, ASC_KEY_ID: keyId, ASC_API_KEY_P8: p8 } = process.env;
  if (!issuer || !keyId || !p8) throw new Error("ASC_ISSUER_ID, ASC_KEY_ID and ASC_API_KEY_P8 must be set");
  return { issuer, keyId, p8 };
}

// token()'s own exp is 600 s out. One command used to mean one token, but
// `beta-text push` can poll for up to 25 minutes, so a single bearer minted
// at the start would be rejected with 401 well before the wait is over.
// Re-mint once within a minute of that 600 s lifetime instead of once per
// process.
const TOKEN_LIFETIME_S = 600;
const TOKEN_REFRESH_MARGIN_S = 60;
let bearer = null; // { value, mintedAt } in epoch seconds, or null before the first call

export function freshToken(now = Math.floor(Date.now() / 1000)) {
  if (!bearer || now - bearer.mintedAt >= TOKEN_LIFETIME_S - TOKEN_REFRESH_MARGIN_S) {
    bearer = { value: token(credentials(), now), mintedAt: now };
  }
  return bearer.value;
}

// Test-only seam: forces the next freshToken() call to mint again, so a test
// can start clean regardless of what an earlier test already cached.
export function _resetBearerForTests() {
  bearer = null;
}

async function api(method, path, body) {
  const r = await fetch(path.startsWith("http") ? path : API + path, {
    method,
    headers: { Authorization: `Bearer ${freshToken()}`, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 204) return null;
  const json = await r.json().catch(() => null);
  if (!r.ok) {
    const why = (json?.errors ?? []).map((e) => `${e.code}: ${e.detail}`).join("; ");
    const err = new Error(`${method} ${path} → ${r.status} ${why}`);
    err.status = r.status;
    throw err;
  }
  return json;
}

// filter[identifier] is a prefix match (de.papamap.app also answers the
// widget), so the exact one is picked here.
async function bundleId(identifier) {
  const r = await api("GET", `/bundleIds?filter[identifier]=${identifier}&filter[platform]=IOS&include=bundleIdCapabilities&limit=200`);
  const hit = r.data.find((b) => b.attributes.identifier === identifier);
  if (!hit) return null;
  const caps = (r.included ?? [])
    .filter((c) => hit.relationships.bundleIdCapabilities.data.some((d) => d.id === c.id))
    .map((c) => c.attributes.capabilityType);
  return { id: hit.id, caps };
}

async function ids() {
  for (const { identifier, name } of BUNDLE_IDS) {
    let b = await bundleId(identifier);
    if (!b) {
      const made = await api("POST", "/bundleIds", {
        data: { type: "bundleIds", attributes: { identifier, name, platform: "IOS" } },
      });
      b = { id: made.data.id, caps: [] };
      console.log(`${identifier}: registered`);
    } else {
      console.log(`${identifier}: already registered`);
    }
    if (!b.caps.includes("APP_GROUPS")) {
      await api("POST", "/bundleIdCapabilities", {
        data: {
          type: "bundleIdCapabilities",
          attributes: { capabilityType: "APP_GROUPS" },
          relationships: { bundleId: { data: { type: "bundleIds", id: b.id } } },
        },
      });
      console.log(`${identifier}: App Groups switched on`);
    }
  }
}

// Idempotent on purpose: a second distribution certificate would be signed for
// the same CSR and buy nothing, and the account only holds a handful. One that
// is already there and is NOT the runner's (made in Xcode, say) has to be
// revoked by hand before this makes a new one — the private key decides.
async function cert(csrPath, outPath) {
  const have = (await api("GET", "/certificates?filter[certificateType]=DISTRIBUTION&limit=200")).data;
  if (have.length) {
    for (const c of have) console.log(`certificate ${c.attributes.serialNumber} exists, expires ${c.attributes.expirationDate} — nothing made`);
    return;
  }
  const made = await api("POST", "/certificates", {
    data: {
      type: "certificates",
      attributes: { certificateType: "DISTRIBUTION", csrContent: readFileSync(csrPath, "utf8") },
    },
  });
  const a = made.data.attributes;
  writeFileSync(outPath, Buffer.from(a.certificateContent, "base64"));
  console.log(`certificate ${a.serialNumber}, expires ${a.expirationDate} → ${outPath}`);
}

// A profile is a snapshot of its App ID: one made before the App Group was
// ticked never learns of it and the archive fails on the entitlement. So the
// profiles are not kept — every build deletes the pair and asks for a new one,
// which costs two requests and no mail to anybody.
async function profiles(dir) {
  mkdirSync(dir, { recursive: true });
  const certs = (await api("GET", "/certificates?filter[certificateType]=DISTRIBUTION&limit=200")).data;
  if (!certs.length) throw new Error("no distribution certificate on the account — run `cert` first");
  for (const { identifier } of BUNDLE_IDS) {
    const b = await bundleId(identifier);
    if (!b) throw new Error(`${identifier} is not registered — run \`ids\` first`);
    const name = profileName(identifier);
    const old = await api("GET", `/profiles?filter[name]=${encodeURIComponent(name)}&limit=200`);
    for (const p of old.data.filter((p) => p.attributes.name === name)) await api("DELETE", `/profiles/${p.id}`);
    const made = await api("POST", "/profiles", {
      data: {
        type: "profiles",
        attributes: { name, profileType: "IOS_APP_STORE" },
        relationships: {
          bundleId: { data: { type: "bundleIds", id: b.id } },
          certificates: { data: certs.map((c) => ({ type: "certificates", id: c.id })) },
        },
      },
    });
    const a = made.data.attributes;
    const file = join(dir, `${a.uuid}.mobileprovision`);
    const content = Buffer.from(a.profileContent, "base64");
    writeFileSync(file, content);
    // The profile is a CMS envelope around a plain-text plist, so the one
    // thing worth checking before an eight-minute archive can be read off it.
    if (!content.toString("latin1").includes("group.de.papamap.app")) {
      throw new Error(`${name} carries no App Group: create group.de.papamap.app on developer.apple.com ` +
                      `(Identifiers → App Groups) and tick it on ${identifier} (App Groups → Configure)`);
    }
    // The app alone asks for the age range (App.entitlements); the widget's App ID never has it.
    if (identifier === "de.papamap.app" && !content.toString("latin1").includes("com.apple.developer.declared-age-range")) {
      throw new Error(`${name} carries no Declared Age Range: tick it on ${identifier} on developer.apple.com (Identifiers)`);
    }
    console.log(`${name} → ${file}`);
  }
}

// --- TestFlight "What to Test" text -----------------------------------------
//
// Docs consulted (2026-09-21):
//   https://developer.apple.com/documentation/appstoreconnectapi/betaapplocalization
//   https://developer.apple.com/documentation/appstoreconnectapi/betabuildlocalization
//   https://developer.apple.com/documentation/appstoreconnectapi/betabuildlocalization/attributes-data.dictionary
//     (the locale table for a build-level "What to Test" entry: de-DE, en-US among them)
//   https://developer.apple.com/documentation/appstoreconnectapi/get-v1-builds
//     (processingState: PROCESSING | FAILED | INVALID | VALID)
//   https://developer.apple.com/documentation/appstoreconnectapi/betagroup
//   https://developer.apple.com/documentation/appstoreconnectapi/post-v1-betagroups-_id_-relationships-builds
//   https://developer.apple.com/documentation/appstoreconnectapi/betaappreviewsubmission
//
// Apple's help pages and fastlane's pilot (which has shipped this for years)
// agree on a 4000-character whatsNew limit; nothing here can check that
// against Apple directly, so it is enforced locally before any request.
export const WHATS_NEW_LIMIT = 4000;
export const POLL_INTERVAL_MS = 30_000;
export const POLL_TIMEOUT_MS = 25 * 60 * 1000;

// One `what-to-test.<locale>.txt` file per locale, read from this directory
// unless a test points elsewhere. The filename IS the locale, so a new
// language needs a new file and no code change.
const testflightDir = join(dirname(fileURLToPath(import.meta.url)), "testflight");

export function whatsNewFiles(dir) {
  return readdirSync(dir)
    .map((name) => /^what-to-test\.([\w-]+)\.txt$/.exec(name))
    .filter(Boolean)
    .map(([name, locale]) => ({ locale, file: name, text: readFileSync(join(dir, name), "utf8").trim() }))
    .sort((a, b) => a.locale.localeCompare(b.locale));
}

// The bundle id at BUNDLE_IDS[0] is the app itself; the widget (index 1) has
// no App Store Connect app record or TestFlight page of its own. filter[bundleId]
// is a prefix match, same as bundleId()'s filter[identifier] above — de.papamap.app
// also answers the widget's own app record, if it had one — so the exact match
// is picked here rather than trusting data[0].
export async function appId() {
  const r = await api("GET", `/apps?filter[bundleId]=${BUNDLE_IDS[0].identifier}&limit=200`);
  const hit = r.data.find((a) => a.attributes.bundleId === BUNDLE_IDS[0].identifier);
  if (!hit) throw new Error(`no App Store Connect app found for bundle id ${BUNDLE_IDS[0].identifier}`);
  return hit.id;
}

// filter[version] is exact, but nothing stops two builds (different
// platforms, say) from sharing a CFBundleVersion for one app, and taking the
// first of an unsorted list would then be a guess. Newest first, and refuse
// outright rather than silently act on the wrong build.
export async function findBuild(app, version) {
  const r = await api("GET", `/builds?filter[app]=${app}&filter[version]=${encodeURIComponent(version)}&sort=-uploadedDate&limit=2`);
  if (r.data.length > 1) {
    throw new Error(`build ${version} is ambiguous for this app — more than one build shares that version`);
  }
  return r.data[0] ?? null;
}

async function latestBuild(app) {
  const r = await api("GET", `/builds?filter[app]=${app}&sort=-uploadedDate&limit=1`);
  return r.data[0] ?? null;
}

async function betaAppLocalizations(app) {
  return (await api("GET", `/betaAppLocalizations?filter[app]=${app}&limit=200`)).data;
}

async function betaBuildLocalizations(build) {
  return (await api("GET", `/betaBuildLocalizations?filter[build]=${build}&limit=200`)).data;
}

// A rate limit or a transient 5xx is not App Store Connect's opinion of the
// build, just noise over a 25-minute wait — worth a retry next tick rather
// than aborting the whole push. Anything else 4xx (a bad key, a renamed
// filter) will not fix itself by waiting, so it is left to propagate.
async function findBuildTolerantly(app, version) {
  try {
    return await findBuild(app, version);
  } catch (e) {
    if (e.status === 429 || (e.status && e.status >= 500)) {
      console.log(`build ${version}: ${e.message} — temporary, trying again next poll`);
      return null;
    }
    throw e;
  }
}

// Apple processes an upload after it lands, so the freshly-uploaded build
// answers PROCESSING for a while. Poll until VALID; INVALID/FAILED are dead
// ends (a bad Info.plist, encryption declaration, …) and stop right away
// rather than waiting out the clock for something that will never change.
export async function pollBuild(app, version, { intervalMs = POLL_INTERVAL_MS, timeoutMs = POLL_TIMEOUT_MS } = {}) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const build = await findBuildTolerantly(app, version);
    const state = build?.attributes.processingState;
    if (state === "VALID") return build;
    if (state === "INVALID" || state === "FAILED") {
      throw new Error(`build ${version} is ${state} — App Store Connect rejected the upload, this will not change on its own`);
    }
    if (Date.now() >= deadline) {
      throw new Error(`build ${version} did not reach VALID within ${Math.round(timeoutMs / 60_000)} minutes ` +
                      `(last seen: ${state ?? "not uploaded yet"})`);
    }
    console.log(`build ${version}: ${state ?? "not visible yet"}, waiting…`);
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}

export async function betaTextPull() {
  const app = await appId();
  console.log(`app ${BUNDLE_IDS[0].identifier} → ${app}`);
  console.log("betaAppLocalizations:");
  for (const l of await betaAppLocalizations(app)) console.log(`  ${l.attributes.locale}: ${JSON.stringify(l.attributes.description)}`);
  const build = await latestBuild(app);
  if (!build) { console.log("no builds uploaded yet"); return; }
  console.log(`latest build: ${build.attributes.version} (${build.attributes.processingState})`);
  console.log("betaBuildLocalizations (What to Test):");
  for (const l of await betaBuildLocalizations(build.id)) console.log(`  ${l.attributes.locale}: ${JSON.stringify(l.attributes.whatsNew)}`);
}

// Idempotent: an existing locale is PATCHed, a missing one POSTed. Waits for
// the build to be VALID first — an upload just off the runner is still
// PROCESSING for a few minutes.
export async function betaTextPush(build, { dir = testflightDir, intervalMs, timeoutMs } = {}) {
  if (!build) throw new Error("beta-text push: --build <CFBundleVersion> is required");
  const files = whatsNewFiles(dir);
  if (!files.length) throw new Error(`no what-to-test.*.txt files in ${dir}`);
  for (const f of files) {
    if (!f.text) {
      throw new Error(`${f.file}: empty (or whitespace-only) — refusing to push a blank "What to Test"`);
    }
    if (f.text.length > WHATS_NEW_LIMIT) {
      throw new Error(`${f.file}: ${f.text.length} characters, over Apple's ${WHATS_NEW_LIMIT}-character whatsNew limit`);
    }
  }
  const app = await appId();
  console.log(`waiting for build ${build} to finish processing…`);
  const b = await pollBuild(app, build, { intervalMs, timeoutMs });
  console.log(`build ${build} is VALID (${b.id})`);
  const existing = await betaBuildLocalizations(b.id);
  for (const { locale, text } of files) {
    const have = existing.find((l) => l.attributes.locale === locale);
    if (have) {
      await api("PATCH", `/betaBuildLocalizations/${have.id}`, {
        data: { type: "betaBuildLocalizations", id: have.id, attributes: { whatsNew: text } },
      });
      console.log(`${locale}: updated`);
    } else {
      const made = await api("POST", "/betaBuildLocalizations", {
        data: {
          type: "betaBuildLocalizations",
          attributes: { locale, whatsNew: text },
          relationships: { build: { data: { type: "builds", id: b.id } } },
        },
      });
      console.log(`${locale}: created (${made.data.id})`);
    }
  }
}

// Adds the build to the named group if it is not already a member, then, for
// an external group, submits it for Beta App Review — unless a submission
// for this build already exists, in which case that submission (whatever
// its state: waiting, in review, approved) is treated as done.
export async function betaTextDistribute(build, group) {
  if (!build || !group) throw new Error("beta-text distribute: --build <n> and --group <name> are required");
  const app = await appId();
  const b = await findBuild(app, build);
  if (!b) throw new Error(`build ${build} not found for ${BUNDLE_IDS[0].identifier}`);
  const groups = (await api("GET", `/betaGroups?filter[app]=${app}&filter[name]=${encodeURIComponent(group)}&limit=200`)).data;
  const g = groups.find((x) => x.attributes.name === group);
  if (!g) throw new Error(`no beta group named "${group}" for ${BUNDLE_IDS[0].identifier}`);
  const members = (await api("GET", `/betaGroups/${g.id}/relationships/builds?limit=200`)).data;
  if (members.some((m) => m.id === b.id)) {
    console.log(`${group}: build ${build} already in the group`);
  } else {
    await api("POST", `/betaGroups/${g.id}/relationships/builds`, { data: [{ type: "builds", id: b.id }] });
    console.log(`${group}: build ${build} added to the group`);
  }
  if (g.attributes.isInternalGroup) {
    console.log(`${group}: internal group, no Beta App Review needed`);
    return;
  }
  const submissions = (await api("GET", `/betaAppReviewSubmissions?filter[build]=${b.id}&limit=1`)).data;
  if (submissions.length) {
    console.log(`beta app review for build ${build}: already ${submissions[0].attributes.betaReviewState}`);
  } else {
    await api("POST", "/betaAppReviewSubmissions", {
      data: { type: "betaAppReviewSubmissions", relationships: { build: { data: { type: "builds", id: b.id } } } },
    });
    console.log(`beta app review: submitted build ${build}`);
  }
}

// "--build 125 --group Friends" → { build: "125", group: "Friends" }
function flags(args) {
  const out = {};
  for (let i = 0; i < args.length; i += 2) out[(args[i] ?? "").replace(/^--/, "")] = args[i + 1];
  return out;
}

async function betaText(sub, ...args) {
  const f = flags(args);
  if (sub === "pull") return betaTextPull();
  if (sub === "push") return betaTextPush(f.build);
  if (sub === "distribute") return betaTextDistribute(f.build, f.group);
  throw new Error(`beta-text: unknown subcommand "${sub}" (pull | push | distribute)`);
}

// --- App Store listing texts --------------------------------------------------
//
// Docs consulted (2026-10-01):
//   https://developer.apple.com/documentation/appstoreconnectapi/app_metadata/app_info_localizations
//   https://developer.apple.com/documentation/appstoreconnectapi/app_store/app_store_version_localizations
//   https://developer.apple.com/documentation/appstoreconnectapi/appinfo          (attributes.state)
//   https://developer.apple.com/documentation/appstoreconnectapi/appstoreversion  (attributes.appVersionState)
//
// Name, subtitle and the privacy URL hang off an app info; description,
// keywords, promotional text, the two other URLs and What's New off a version.
// Each exists once per locale, and only the app info / version still being
// prepared takes edits or new locales — a live one is sealed. Which records
// those are is read off their state, the same way fastlane's deliver picks
// its "edit" version; nothing is created here but localizations, so a push
// with no version in preparation stops and says so.
export const EDITABLE_STATES = new Set([
  "PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED", "INVALID_BINARY",
]);

const infoState = (i) => i.attributes.state ?? i.attributes.appStoreState;
const versionState = (v) => v.attributes.appVersionState ?? v.attributes.appStoreState;

// The one record in an editable state, or null. Two would mean the API's
// idea of "being prepared" has changed under this code — refuse, don't guess.
export function pickEditable(records, state) {
  const hits = records.filter((r) => EDITABLE_STATES.has(state(r)));
  if (hits.length > 1) throw new Error(`${hits.length} records are being prepared at once: ${hits.map((r) => r.id).join(", ")}`);
  return hits[0] ?? null;
}

// The Xcode project's MARKETING_VERSION: the version string every build
// carries, so the one an App Store version page has to be named for.
const defaultPbxproj = join(dirname(fileURLToPath(import.meta.url)), "App", "App.xcodeproj", "project.pbxproj");

export function marketingVersion(pbxproj = defaultPbxproj) {
  const found = [...new Set([...readFileSync(pbxproj, "utf8").matchAll(/MARKETING_VERSION = ([^;\s]+);/g)].map((m) => m[1]))];
  if (found.length !== 1) {
    throw new Error(`MARKETING_VERSION is ${found.length ? found.join(" and ") : "missing"} in ${pbxproj} — expected exactly one value`);
  }
  return found[0];
}

// A live version is sealed, so new locales need a version page in
// preparation. When there is none, the next one is created here under the
// project's own MARKETING_VERSION — the page the next release would have made
// by hand — unless a version of that string already exists, in which case the
// project needs a bump, not App Store Connect a duplicate. A page in
// preparation under another string is refused too: a rejected 1.3 pushed from
// a tree that already says 1.3.1 would show 1.3's readers notes for a version
// they do not have.
async function editableVersion(app, pbxproj) {
  const versions = await appStoreVersions(app);
  const have = pickEditable(versions, versionState);
  const want = marketingVersion(pbxproj);
  if (have) {
    const name = have.attributes.versionString;
    if (name !== want) {
      throw new Error(`App Store version ${name} is being prepared (${versionState(have)}), but MARKETING_VERSION is ${want} — ` +
                      `push from the commit that built ${name}`);
    }
    return have;
  }
  const clash = versions.find((v) => v.attributes.versionString === want);
  if (clash) {
    throw new Error(`no App Store version is being prepared, and ${want} already exists (${versionState(clash)}) — ` +
                    "bump MARKETING_VERSION in the Xcode project first");
  }
  const made = await api("POST", "/appStoreVersions", {
    data: {
      type: "appStoreVersions",
      attributes: { versionString: want, platform: "IOS" },
      relationships: { app: { data: { type: "apps", id: app } } },
    },
  });
  console.log(`created App Store version ${want} (${made.data.id}): none was being prepared`);
  const fresh = pickEditable(await appStoreVersions(app), versionState);
  if (!fresh) throw new Error(`version ${want} was created but is not listed as being prepared — look at App Store Connect`);
  return fresh;
}

const appInfos = async (app) => (await api("GET", `/apps/${app}/appInfos?limit=200`)).data;
const appInfoLocalizations = async (info) => (await api("GET", `/appInfos/${info}/appInfoLocalizations?limit=200`)).data;
const appStoreVersions = async (app) =>
  (await api("GET", `/apps/${app}/appStoreVersions?filter[platform]=IOS&limit=200`)).data;
const versionLocalizations = async (version) =>
  (await api("GET", `/appStoreVersions/${version}/appStoreVersionLocalizations?limit=200`)).data;

export async function listingsPull() {
  const app = await appId();
  const a = await api("GET", `/apps/${app}`);
  console.log(`app ${BUNDLE_IDS[0].identifier} → ${app}, primary locale ${a.data.attributes.primaryLocale}`);
  for (const info of await appInfos(app)) {
    console.log(`appInfo ${info.id} (${infoState(info)}):`);
    for (const l of await appInfoLocalizations(info.id)) {
      const { locale, name, subtitle, privacyPolicyUrl } = l.attributes;
      console.log(`  ${locale}: ${JSON.stringify({ name, subtitle, privacyPolicyUrl })}`);
    }
  }
  for (const v of await appStoreVersions(app)) {
    console.log(`version ${v.attributes.versionString} (${versionState(v)}, ${v.id}):`);
    for (const l of await versionLocalizations(v.id)) {
      const { locale, ...rest } = l.attributes;
      console.log(`  ${locale}: ${JSON.stringify(rest)}`);
    }
  }
}

// PATCH when the locale exists and differs, POST when it is missing, nothing
// when it already reads the same — so a rerun is free and the log says what
// moved. `have` is the store's list for this parent, fetched once.
async function upsertLocalization(type, have, locale, attributes, relationships) {
  const existing = have.find((r) => r.attributes.locale === locale);
  if (!existing) {
    const made = await api("POST", `/${type}`, { data: { type, attributes: { locale, ...attributes }, relationships } });
    console.log(`${type} ${locale}: created (${made.data.id})`);
  } else if (same(existing.attributes, attributes)) {
    console.log(`${type} ${locale}: unchanged`);
  } else {
    await api("PATCH", `/${type}/${existing.id}`, { data: { type, id: existing.id, attributes } });
    console.log(`${type} ${locale}: updated`);
  }
}

export async function listingsPush({ dir = listingsDir, pbxproj = defaultPbxproj } = {}) {
  const listings = readListings(dir);   // every file validated before the first request
  const app = await appId();
  const version = await editableVersion(app, pbxproj);
  // Read after the version: a new version page is what makes an app info
  // (name, subtitle) editable, and it shows up as a second record.
  const info = pickEditable(await appInfos(app), infoState);
  console.log(`version ${version.attributes.versionString} (${versionState(version)}, ${version.id})` +
              (info ? `, app info ${info.id} (${infoState(info)})` : ", no app info being prepared"));
  const skipped = listings.filter((l) => !ASC_LOCALES[l.lang]).map((l) => l.lang);
  const pushable = listings.filter((l) => ASC_LOCALES[l.lang]);
  // The app info goes first, for every language, and the version's records
  // are listed only after that: a locale added to the app info is added to
  // the version in preparation by App Store Connect itself (empty), so a list
  // taken earlier makes the version's POST a 409 DUPLICATE (run 36842271431).
  if (info) {
    const infoHave = await appInfoLocalizations(info.id);
    for (const l of pushable) {
      await upsertLocalization("appInfoLocalizations", infoHave, ASC_LOCALES[l.lang], ascAppInfoAttributes(l),
                               { appInfo: { data: { type: "appInfos", id: info.id } } });
    }
  }
  const versionHave = await versionLocalizations(version.id);
  for (const l of pushable) {
    await upsertLocalization("appStoreVersionLocalizations", versionHave, ASC_LOCALES[l.lang], ascVersionAttributes(l),
                             { appStoreVersion: { data: { type: "appStoreVersions", id: version.id } } });
  }
  if (!info) console.log("name, subtitle and privacy URL left as they are (no app info being prepared)");
  if (skipped.length) console.log(`no App Store locale for: ${skipped.join(", ")}`);
}

async function listings(sub) {
  if (sub === "pull") return listingsPull();
  if (sub === "push") return listingsPush();
  throw new Error(`listings: unknown subcommand "${sub}" (pull | push)`);
}

// Apple names the same state twice: appStoreState (the old name, READY_FOR_SALE)
// and appVersionState (READY_FOR_DISTRIBUTION), and a superseded version shows
// REPLACED_WITH_NEW_VERSION. All were live, so all are backfilled (ios/1.3.3
// went missing that way); WAITING_FOR_REVIEW and the like are not.
const LIVE_STATES = new Set(["READY_FOR_SALE", "READY_FOR_DISTRIBUTION", "REPLACED_WITH_NEW_VERSION"]);
// The build number is the
// attached build's CFBundleVersion, which app-build.yml sets to run_number.
async function liveTagsCmd(...args) {
  const r = await api("GET", `/apps/${await appId()}/appStoreVersions?filter[platform]=IOS&include=build&limit=200`);
  const builds = new Map((r.included ?? []).filter((i) => i.type === "builds").map((b) => [b.id, b.attributes.version]));
  const live = r.data
    .filter((v) => [v.attributes.appVersionState, v.attributes.appStoreState].some((s) => LIVE_STATES.has(s)))
    .map((v) => ({ version: v.attributes.versionString, build: builds.get(v.relationships?.build?.data?.id) }));
  await liveTags("ios", live, args);
}

if (process.argv[1] && import.meta.url.endsWith(process.argv[1].split("/").pop())) {
  const [cmd, ...args] = process.argv.slice(2);
  const run = { ids, cert, profiles, "beta-text": betaText, listings, "live-tags": liveTagsCmd }[cmd];
  if (!run || (cmd === "cert" && args.length !== 2) || (cmd === "profiles" && args.length !== 1) ||
      (cmd === "beta-text" && args.length < 1) || (cmd === "listings" && args.length !== 1)) {
    console.error("usage: asc.mjs ids | cert <csr> <out.cer> | profiles <dir> | beta-text pull | " +
                  "beta-text push --build <n> | beta-text distribute --build <n> --group <name> | " +
                  "listings pull | listings push | live-tags [--push]");
    process.exit(2);
  }
  run(...args).catch((e) => { console.error(String(e.message ?? e)); process.exit(1); });
}
