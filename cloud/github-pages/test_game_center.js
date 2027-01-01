'use strict';
// Run with Playwright and Chromium installed: node cloud/github-pages/test_game_center.js [pages-directory]
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');

async function test() {
  const root = process.argv[2] || path.resolve(__dirname, '../..');
  const browser = await chromium.launch({executablePath: process.env.SBB_CHROME || undefined});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.setContent('<div id="gameCenterContent"><strong id="gcStatus">P1</strong><div id="gcSections"></div><div id="gcOverview"></div></div>');
    await page.evaluate(() => {
      window.game = {competitionId: 'CFB', scoreboard: {
        away: {team: {name: "O'Brien"}}, home: {team: {name: '"Quoted"'}},
        periods: [{label: 1, away: 7, home: 0}], winProbability: [{away: 75, home: 25}]
      }};
      window.SBB_SELECTED_EVENT = {get: () => window.game};
      window.SBB_GAME_CENTER = {peek: () => window.game};
      // Trip a breaker on the original regression so timers and the test runner aren't starved.
      window.observed = 0;
      window.MutationObserver = class extends MutationObserver {
        constructor(callback) {
          super((records, observer) => {
            if (++window.observed > 32) observer.disconnect();
            else callback(records, observer);
          });
        }
      };
    });
    await page.addScriptTag({path: path.join(root, 'architecture/game-center-multisport-view.js')});
    assert.ok(await page.evaluate(() => window.observed < 32), 'Game Center repeatedly observes its own updates');
    const result = await page.evaluate(async () => {
      const tick = () => new Promise(resolve => setTimeout(resolve, 0));
      const line = () => document.querySelector('#gcPersistentSummary .gc-linescore');
      const original = line();
      const overview = document.getElementById('gcOverview');
      overview.textContent = 'Unrelated tab change';
      await tick();
      const stable = line() === original;
      const teams = Array.from(line().querySelectorAll('.gc-lines-team'), el => el.textContent);
      window.game.scoreboard.periods[0].away = 14;
      document.getElementById('gcStatus').textContent = 'P2';
      await tick();
      const away = line().querySelector('td').textContent;
      const period = document.getElementById('gcStatus').textContent;
      document.getElementById('gcPersistentSummary').remove();
      await tick();
      const restored = line()?.querySelector('td').textContent;
      window.game = null;
      window.dispatchEvent(new Event('sbb:selected-event-cleared'));
      await tick();
      return {stable, teams, away, period, restored, cleared: !line(), settled: window.observed < 32};
    });
    assert.deepEqual(errors, []);
    assert.deepEqual(result, {stable: true, teams: ["O'Brien", '"Quoted"'], away: '14', period: 'Q2', restored: '14', cleared: true, settled: true});
    console.log('PASS Game Center settles with quoted team names and responds to live updates and selection changes');
  } finally {
    await browser.close();
  }
}

test().catch(error => { console.error(error); process.exitCode = 1; });
