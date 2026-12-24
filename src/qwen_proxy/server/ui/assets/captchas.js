// Which account the captcha banner and the verification page are about. Each account has its own Chrome, captcha and login:
// one account is shown, the others that need the person are listed with it. Only app.js draws and acts.

const SOLVED = ["solved", "auto-solved"];
const KEEP_MS = 12_000; // a status without the accounts, while accounts.json is just being replaced, changes nothing
const isOpen = (captcha) => Boolean(captcha?.pending || captcha?.blocked);
const needsPerson = (captcha) => Boolean(captcha?.blocked || (captcha?.pending && !captcha.solver?.solving));

/** One account. A login that the proxy leaves to the person is shown like a captcha that waits. */
function rowOf(id, label, own, login) {
  const captcha = isOpen(own) || !login?.waiting ? own : { ...own, ...login.waiting, pending: true, login: true };
  return { id, label, own, login, captcha };
}

const since = ({ captcha }) => captcha.since ?? captcha.blocked?.since ?? Infinity;

/** Every account, the default one (id null) first. Without added accounts it has no label. */
function rowsOf(health, added) {
  return [rowOf(null, added.length ? "default" : null, health?.captcha, health?.login),
    ...added.map((row) => rowOf(row.id, row.label ?? row.id, row.captcha ?? { pending: false }, row.login))];
}

export function createCaptchas() {
  let shown; // undefined until something was
  let chosen; // by a click or the page's address; null is the default account
  const waited = new Map(); // id -> what was open there at the last look
  const solved = new Set(); // ids whose last one was solved while this page was open

  // A captcha waits minutes at most, a block runs out by itself, and the solver may still not need anybody.
  const rank = ({ id, captcha }) => (!needsPerson(captcha) ? 3 : id === chosen ? 0 : captcha.pending ? 1 : 2);

  let added = []; // the accounts of the last status that had them
  let seen = 0;

  function addedOf(health) {
    const now = Array.isArray(health?.accounts?.browser) ? health.accounts.browser.filter(Boolean) : [];
    if (now.length) seen = Date.now();
    if (now.length || Date.now() - seen > KEEP_MS) added = now;
    return added;
  }

  function look(rows) {
    for (const { id, captcha, login } of rows) {
      const before = waited.get(id);
      if (isOpen(captcha)) {
        waited.set(id, captcha);
        solved.delete(id);
      } else if (waited.delete(id) && (before.login ? login?.last === "by_person" : SOLVED.includes(captcha?.last_outcome))) {
        solved.add(id);
      }
    }
  }

  /**
   * The account to show, `others` that need the person too, and `own`, the default account's captcha. `opened`: the added
   * account in the page's address, which stays, open or not; an id the status does not have is as none. `solved`: it is
   * done here; `left`: the label of the account shown until now, when that one is.
   */
  function pick(health, opened) {
    const rows = rowsOf(health, addedOf(health));
    look(rows);
    const page = opened ? rows.find(({ id }) => id === opened) : undefined;
    if (!rows.some(({ id, captcha }) => id === chosen && needsPerson(captcha))) chosen = undefined;
    const open = rows.filter(({ captcha }) => isOpen(captcha));
    // The one shown stays; else who has waited longest, whose Chrome is the one in front.
    open.sort((a, b) => rank(a) - rank(b) || (b.id === shown) - (a.id === shown) || since(a) - since(b));
    const before = rows.find(({ id }) => id === shown);
    const done = (row) => Boolean(row?.label && solved.has(row.id));
    const first = page ?? open[0] ?? (done(before) ? before : rows[0]);
    const left = first !== before && done(before) ? before.label : null;
    shown = first.id;
    return {
      id: first.id, captcha: first.captcha, label: page || isOpen(first.captcha) || done(first) ? first.label : null,
      solved: done(first), left, own: rows[0].own, others: open.filter((row) => row !== first && needsPerson(row.captcha)),
    };
  }

  return { pick, choose(id) { chosen = id; } };
}
