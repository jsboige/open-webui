// i18next-parser.fork.config.ts
//
// Fork override of i18next-parser.config.ts, used by `npm run i18n:parse`.
//
// Why: parts of the UI resolve keys dynamically (e.g. settings.admin.*,
// settings.personal.shortcuts.*), which the static JavascriptLexer cannot see. With
// the upstream setting `keepRemoved: false` the extractor deletes those live keys
// from every non-English catalog: on this tree it rewrote 64 locale files and removed
// 58 keys, 39 of which are still referenced from src/. The CI step "Verify i18n
// strings" would therefore leave a dirty tree - failing the next `git diff
// --exit-code` - and committing the rewrite would silently drop working translations.
//
// `keepRemoved: true` keeps stale keys in place while still adding the new keys the
// lexer does find, so the step verifies "every extracted key exists in every locale"
// without destroying anything. Stale-key cleanup stays a deliberate, manual gesture.
import base from './i18next-parser.config';

export default {
	...base,
	keepRemoved: true
};
