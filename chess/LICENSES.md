# Licences of the parts used by Li Chess

| Part | Files | Licence |
|---|---|---|
| Stockfish 19 (lite, single-threaded WebAssembly build by stockfish.js) | `vendor/stockfish-19-lite-single.js`, `vendor/stockfish-19-lite-single.wasm` | GNU GPL v3 ([`vendor/stockfish.COPYING.txt`](vendor/stockfish.COPYING.txt)); source: https://github.com/official-stockfish/Stockfish and https://github.com/nmrugg/stockfish.js |
| Stockfish 19 (full, single-threaded WebAssembly build by stockfish.js), optional | `vendor/stockfish-19-single.js`; its `.wasm` is downloaded by the reader's browser from https://unpkg.com/stockfish@19.0.2/ | GNU GPL v3, as above; source: as above |
| chess.js 1.4.0 | `vendor/chess.js` | BSD 2-Clause ([`vendor/chess.js.LICENSE.txt`](vendor/chess.js.LICENSE.txt)); source: https://github.com/jhlywa/chess.js |
| Chess pieces "cburnett" by Colin M.L. Burnett (as used by Lichess) | `pieces/*.svg` | GNU GPL v2 or later; source: https://github.com/lichess-org/lila/tree/master/public/piece/cburnett |
| Opening names and positions, from [lichess-org/chess-openings](https://github.com/lichess-org/chess-openings) | `vendor/openings.json` (made from its `a.tsv` to `e.tsv`) | CC0 1.0, public domain |
| Li Chess itself | `index.html`, `app.js`, `review.js`, the logo and icons | Distributed with the parts above under GNU GPL v3; the source is this public repository |

Games are read from the Chess.com Published-Data API and the Lichess API by your browser, and stay on your device.
