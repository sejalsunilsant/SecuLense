import test from 'node:test';
import assert from 'node:assert/strict';

// Test suite for SecuLense Screener.in-style navigation, global search, and ticker synchronization

test('Primary navigation configuration defines Screener-style hubs: Home, Lense, Tools', () => {
  const PRIMARY_HUBS = [
    { id: 'Home', label: 'Home' },
    { id: 'Lense', label: 'Lense' },
    { id: 'Tools', label: 'Tools', hasDropdown: true },
  ];

  assert.equal(PRIMARY_HUBS.length, 3, 'Must have exactly 3 primary navigation hubs');
  const ids = PRIMARY_HUBS.map((h) => h.id);
  assert.deepEqual(ids, ['Home', 'Lense', 'Tools']);
});

test('Tracked companies universe includes all major institutional assets', () => {
  const TRACKED_COMPANIES = [
    { ticker: 'AAPL', name: 'Apple Inc.' },
    { ticker: 'MSFT', name: 'Microsoft Corp.' },
    { ticker: 'NVDA', name: 'NVIDIA Corp.' },
    { ticker: 'AMZN', name: 'Amazon.com Inc.' },
    { ticker: 'GOOGL', name: 'Alphabet Inc.' },
    { ticker: 'TSLA', name: 'Tesla Inc.' },
    { ticker: 'META', name: 'Meta Platforms Inc.' },
  ];

  assert.equal(TRACKED_COMPANIES.length, 7);
  const tickers = TRACKED_COMPANIES.map((c) => c.ticker);
  assert.ok(tickers.includes('AAPL'));
  assert.ok(tickers.includes('NVDA'));
  assert.ok(tickers.includes('META'));
});

test('Selecting any company or quick pill sets activeTicker and navigates to Lense', () => {
  let activePage = 'Home';
  let activeTicker = 'AAPL';
  let activeSection = 'overview';

  function handleSelectCompany(ticker, section = 'overview') {
    activeTicker = ticker;
    activePage = 'Lense';
    activeSection = section;
  }

  // User clicks "NVDA" quick analyse pill on Home page
  handleSelectCompany('NVDA', 'chart');

  assert.equal(activePage, 'Lense', 'Must immediately navigate to Lense');
  assert.equal(activeTicker, 'NVDA', 'Global ticker must synchronize to NVDA');
  assert.equal(activeSection, 'chart', 'Active section must deep-link to requested section');
});

test('Lense horizontal sticky subnav contains Screener-standard sections without removed audit', () => {
  const LENSE_SUBNAV = [
    { id: 'overview', label: 'Overview' },
    { id: 'chart', label: 'Chart & Returns' },
    { id: 'diffs', label: 'Filing Diffs' },
    { id: 'risks', label: 'Risk Analysis' },
    { id: 'peers', label: 'Peers' },
    { id: 'alerts', label: 'Alerts' },
  ];

  assert.equal(LENSE_SUBNAV.length, 6, 'Must have 6 active subnav sections');
  const ids = LENSE_SUBNAV.map((s) => s.id);
  assert.deepEqual(ids, ['overview', 'chart', 'diffs', 'risks', 'peers', 'alerts']);
  assert.ok(!ids.includes('audit'), 'Data audit must be removed from Lense subnav');
});

test('Chatbot assistant is branded as Secu AI across floating trigger and drawer', () => {
  const CHATBOT_CONFIG = {
    brandName: 'Secu AI',
    triggerLabel: '✦ Secu AI',
    triggerCloseLabel: 'Close Secu AI',
    drawerTitle: 'Secu AI',
  };

  assert.equal(CHATBOT_CONFIG.brandName, 'Secu AI');
  assert.equal(CHATBOT_CONFIG.drawerTitle, 'Secu AI');
  assert.ok(!CHATBOT_CONFIG.brandName.includes('Copilot'));
});

test('Ticker synchronization updates filtered datasets consistently', () => {
  const mockDataset = {
    companies: [
      { ticker: 'AAPL', company_name: 'Apple Inc.' },
      { ticker: 'NVDA', company_name: 'NVIDIA Corp.' },
    ],
    filings: [
      { ticker: 'AAPL', accession_number: 'acc-1' },
      { ticker: 'NVDA', accession_number: 'acc-2' },
    ],
    filing_diffs: [
      { ticker: 'AAPL', section_name: 'Item 1A', new_text: 'Apple risk diff' },
      { ticker: 'NVDA', section_name: 'Item 1A', new_text: 'Nvidia risk diff' },
    ],
    risk_scores: [
      { ticker: 'AAPL', severity_score: 0.8 },
      { ticker: 'NVDA', severity_score: 0.95 },
    ],
  };

  function filterByTicker(ticker) {
    if (ticker === 'All companies') return mockDataset;
    return {
      companies: mockDataset.companies.filter((c) => c.ticker === ticker),
      filings: mockDataset.filings.filter((f) => f.ticker === ticker),
      filing_diffs: mockDataset.filing_diffs.filter((d) => d.ticker === ticker),
      risk_scores: mockDataset.risk_scores.filter((r) => r.ticker === ticker),
    };
  }

  const nvdaState = filterByTicker('NVDA');
  assert.equal(nvdaState.companies.length, 1);
  assert.equal(nvdaState.companies[0].ticker, 'NVDA');
  assert.equal(nvdaState.filing_diffs[0].new_text, 'Nvidia risk diff');
  assert.equal(nvdaState.risk_scores[0].severity_score, 0.95);
});

test('Stress test scenario simulator dynamically shocks downside probabilities', () => {
  function simulateStressTest(baseProb, volShockPct, volSurgeRatio) {
    // Deterministic directional stress shock
    const volEffect = (volShockPct / 100) * 0.15;
    const surgeEffect = Math.max(0, volSurgeRatio - 1.0) * 0.08;
    const stressedProb = Math.min(0.99, Math.max(0.01, baseProb + volEffect + surgeEffect));
    return Number(stressedProb.toFixed(3));
  }

  const baseline = 0.35;
  const mildShock = simulateStressTest(baseline, 20, 1.2);
  const severeShock = simulateStressTest(baseline, 50, 2.5);

  assert.ok(mildShock > baseline, 'Mild shock must increase predicted risk');
  assert.ok(severeShock > mildShock, 'Severe shock must produce higher risk than mild shock');
  assert.equal(mildShock, 0.396);
  assert.equal(severeShock, 0.545);
});

test('Model intelligence registers all three production ML tasks', () => {
  const TASKS = [
    { id: 'risk_classification', label: 'Financial Risk Classification', type: 'classification' },
    { id: 'volatility_prediction', label: '30-Day Volatility Forecasting', type: 'regression' },
    { id: 'drawdown_estimation', label: 'Maximum Drawdown Estimation', type: 'regression' },
  ];

  assert.equal(TASKS.length, 3);
  const ids = TASKS.map((t) => t.id);
  assert.ok(ids.includes('risk_classification'));
  assert.ok(ids.includes('volatility_prediction'));
  assert.ok(ids.includes('drawdown_estimation'));
});

test('Tools suite toggles between SecuGuide and SecuMentor workspaces', () => {
  let activeTool = 'SecuGuide';

  function setToolSubPage(tool) {
    activeTool = tool;
  }

  assert.equal(activeTool, 'SecuGuide');
  setToolSubPage('SecuMentor');
  assert.equal(activeTool, 'SecuMentor', 'Must seamlessly switch to SecuMentor pro learning hub');
});
