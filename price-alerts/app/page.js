import Script from "next/script";

export default function HomePage() {
  return (
    <>
      <header>
        <div>
          <h1>Price alerts</h1>
          <p>Arcus, Hyperliquid, Hyperliquid xyz, and Lighter. Margin usage for Hyperliquid and Lighter.</p>
        </div>
        <div className="header-meta">
          <span id="clock">waiting for prices</span>
          <button id="notify" type="button">Enable browser alerts</button>
        </div>
      </header>

      <div id="banner" className="banner hidden">
        <span id="banner-text"></span>
        <button id="stop-all" type="button">Stop</button>
      </div>
      <p id="error" className="error hidden"></p>

      <main>
        <section className="panel">
          <h2>Watch</h2>
          <label>
            Ticker
            <input id="ticker" list="tickers" defaultValue="NATGAS" autoComplete="off" />
            <datalist id="tickers"></datalist>
          </label>
          <div id="board" className="board"></div>
        </section>

        <section className="panel">
          <h2>New alert</h2>
          <form id="rule-form">
            <label>
              Kind
              <select id="kind" defaultValue="price">
                <option value="price">Price</option>
                <option value="spread">Spread (bps)</option>
              </select>
            </label>
            <label>
              Field
              <select id="field" defaultValue="mark">
                <option value="mark">Mark</option>
                <option value="mid">Mid</option>
                <option value="last">Last</option>
              </select>
            </label>
            <fieldset id="price-venues">
              <legend>Venues</legend>
              <label><input type="checkbox" name="venue" value="arcus" defaultChecked /> Arcus</label>
              <label><input type="checkbox" name="venue" value="hyperliquid" defaultChecked /> Hyperliquid</label>
              <label><input type="checkbox" name="venue" value="xyz" defaultChecked /> Hyperliquid xyz</label>
              <label><input type="checkbox" name="venue" value="lighter" defaultChecked /> Lighter</label>
            </fieldset>
            <div id="spread-venues" className="hidden">
              <label>
                First venue
                <select id="first-venue" defaultValue="xyz">
                  <option value="xyz">Hyperliquid xyz</option>
                  <option value="lighter">Lighter</option>
                  <option value="hyperliquid">Hyperliquid</option>
                  <option value="arcus">Arcus</option>
                </select>
              </label>
              <label>
                Second venue
                <select id="second-venue" defaultValue="lighter">
                  <option value="lighter">Lighter</option>
                  <option value="xyz">Hyperliquid xyz</option>
                  <option value="hyperliquid">Hyperliquid</option>
                  <option value="arcus">Arcus</option>
                </select>
              </label>
            </div>
            <label>
              Trigger when
              <select id="op" defaultValue="above">
                <option value="above">at or above</option>
                <option value="below">at or below</option>
              </select>
            </label>
            <label>
              Threshold
              <input id="threshold" type="number" step="any" required />
            </label>
            <label id="mode-wrap">
              Fire if
              <select id="mode" defaultValue="any">
                <option value="any">any selected venue</option>
                <option value="all">all selected venues</option>
              </select>
            </label>
            <button type="submit">Arm alert</button>
          </form>
        </section>

        <section className="panel wide">
          <h2>Portfolio margin</h2>
          <form id="margin-form" className="margin-form">
            <label>
              Address
              <input id="address" autoComplete="off" placeholder="0x…" />
            </label>
            <button type="submit">Check</button>
          </form>
          <div id="margin-board" className="board"></div>
          <form id="margin-rule-form" className="margin-form">
            <fieldset>
              <legend>Alert venues</legend>
              <label><input type="checkbox" name="margin-venue" value="hyperliquid" defaultChecked /> Hyperliquid</label>
              <label><input type="checkbox" name="margin-venue" value="lighter" defaultChecked /> Lighter</label>
            </fieldset>
            <label>
              Alert when usage is at or above
              <input id="margin-threshold" type="number" step="any" defaultValue="80" required />
            </label>
            <label>
              Fire if
              <select id="margin-mode" defaultValue="any">
                <option value="any">any selected venue</option>
                <option value="all">all selected venues</option>
              </select>
            </label>
            <button type="submit">Arm margin alert</button>
          </form>
        </section>

        <section className="panel wide">
          <div className="panel-head">
            <h2>Armed rules</h2>
            <div className="rule-actions">
              <button id="activate-all" type="button" className="hidden">Activate all</button>
              <button id="stop-rules" type="button" className="hidden">Stop all</button>
              <button id="export-rules" type="button">Export</button>
              <button id="import-rules" type="button">Import</button>
              <input id="import-file" type="file" accept="application/json,.json" hidden />
            </div>
          </div>
          <label className="import-replace">
            <input id="replace-rules" type="checkbox" defaultChecked />
            Replace current rules on import
          </label>
          <div id="rules" className="stack"></div>
        </section>

        <section className="panel wide">
          <h2>Alert log</h2>
          <div id="alerts" className="stack"></div>
        </section>
      </main>
      <Script src="/app.js" strategy="afterInteractive" />
    </>
  );
}
