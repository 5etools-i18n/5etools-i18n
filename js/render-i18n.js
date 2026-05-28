// render-i18n.js — runtime localization of 5etools content-link tags.
//
// What this does:
//   For every content-link tag (e.g. {@spell fireball|PHB}), 5etools shows
//   the tag's lookup key as visible text by default. This plugin swaps
//   that visible text for the canonical French translation from the
//   glossary, so a French reader sees "Boule de feu" instead of "fireball"
//   even when the JSON data wasn't translated to include an explicit
//   displayText.
//
// How it integrates:
//   Loaded AFTER js/render.js and after the two browser-bundled assets:
//     <script src="i18n/web/tag-glossary-map.js"></script>
//     <script src="i18n/web/glossary-fr.js"></script>
//     <script src="js/render-i18n.js"></script>
//
//   Those assets are produced by `scripts/build_renderer_assets.py`.
//
// Activation:
//   The plugin only acts when a language is selected via either:
//     - URL query   ?lang=fr
//     - localStorage  '5etools-lang'
//   If neither is set, the page renders English as before (no patching).
//
// Out of scope (for v1):
//   - Localizing ribbon text ("Casting Time", "Components", etc.) — those
//     live in render-*.js helpers; will be done in a follow-up that targets
//     specific labels.
//   - Loading multiple languages or switching at runtime — refresh the
//     page after changing the lang param/localStorage.
//   - Content-link tags WITH an explicit displayText (parts[2]). Those are
//     honored verbatim because translate.py already wrote French into them.

(function () {
	"use strict";

	// ---------- pick a language --------------------------------------------

	function detectLang () {
		try {
			const qs = new URLSearchParams(window.location.search);
			const fromUrl = qs.get("lang");
			if (fromUrl) {
				localStorage.setItem("5etools-lang", fromUrl);
				return fromUrl;
			}
			return localStorage.getItem("5etools-lang");
		} catch (e) { return null; }
	}

	const lang = detectLang();
	if (!lang) return;   // English mode: leave the renderer untouched.

	// ---------- gather the assets ------------------------------------------

	const tagToFile = window.__I18N_TAG_TO_FILE__;
	const glossary  = window.__I18N_GLOSSARY__;

	if (!tagToFile || !glossary) {
		// Build assets weren't loaded (HTML wasn't injected, or the
		// .js files 404'd). Fail soft: don't break the page.
		console.warn(`[i18n] no assets for lang=${lang} — page stays in English. ` +
		             `Run scripts/build_renderer_assets.py and add the <script> tags.`);
		return;
	}

	// ---------- build case-insensitive index per file ----------------------

	// {file: Map<lowercased-key, translation>}.
	// A Map keeps the index light and lookup O(1).
	const ciIndex = Object.create(null);
	for (const [file, entries] of Object.entries(glossary)) {
		const m = new Map();
		for (const [k, v] of Object.entries(entries)) m.set(k.toLowerCase(), v);
		ciIndex[file] = m;
	}

	function localizeKey (tagName, englishKey) {
		const file = tagToFile[tagName];
		if (!file) return null;
		const idx = ciIndex[file];
		if (!idx) return null;
		return idx.get(englishKey.toLowerCase()) || null;
	}

	// ---------- monkey-patch _getStripped ----------------------------------

	// Sanity-check the patch target. If the renderer's internal class layout
	// changes upstream, fail loudly in console instead of silently no-op'ing.
	const target = window.Renderer
	            && window.Renderer.tag
	            && window.Renderer.tag._TagPipedDisplayTextThird;
	if (!target || typeof target.prototype._getStripped !== "function") {
		console.error("[i18n] Renderer.tag._TagPipedDisplayTextThird._getStripped " +
		              "not found — render-i18n.js may need updating against " +
		              "the current render.js. Skipping patch.");
		return;
	}

	const _origStripped = target.prototype._getStripped;
	target.prototype._getStripped = function (tag, text) {
		const parts = window.Renderer.splitTagByPipe(text);

		// 1. Explicit displayText in slot 2 wins. translate.py has already
		// written French there when grammatical inflection was needed.
		if (parts.length >= 3 && parts[2]) return parts[2];

		// 2. Look up the lookup key in the glossary for this tag.
		const tr = localizeKey(this.tagName, parts[0]);
		if (tr) return tr;

		// 3. Fall back to the original behavior (English key).
		return _origStripped.call(this, tag, text);
	};

	// Expose a tiny debug surface so the user can poke at it in DevTools.
	window.Renderer.i18n = {
		lang,
		filesCount: Object.keys(glossary).length,
		entriesCount: Object.values(glossary).reduce((n, m) => n + Object.keys(m).length, 0),
		lookup: localizeKey,
	};
	console.info(`[i18n] active: lang=${lang}, ` +
	             `${window.Renderer.i18n.entriesCount} entries across ` +
	             `${window.Renderer.i18n.filesCount} glossary files.`);
})();
