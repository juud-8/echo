//! Text from outside (web pages, mail, documents, window and file names):
//! `freefall/safety/outside.py` in Rust. The Python module is the reference
//! and says why each rule exists. `outside_tables.rs` holds its patterns and
//! word lists; `tests/outside.rs` runs its cases.

use std::sync::LazyLock;

use freefall_pycompat::pattern::Flags;
use freefall_pycompat::re::{PyRe, group};
use freefall_pycompat::text;

use crate::outside_tables::{
    CALLED, DIGITS, GENERIC, HIDDEN, KEYS, KNOWN, LABELLED, ORDERS, OWN, OWN_TITLE, SECOND, SHARED, WEB,
};
pub use crate::outside_tables::{LOOKS, TYPES};

fn no_case(pattern: &str) -> PyRe {
    PyRe::new(
        pattern,
        Flags {
            ignore_case: true,
            ..Flags::default()
        },
    )
}

static RE_ORDERS: LazyLock<Vec<PyRe>> = LazyLock::new(|| ORDERS.iter().map(|p| no_case(p)).collect());
static RE_WEB: LazyLock<PyRe> = LazyLock::new(|| no_case(WEB));
static RE_LABELLED: LazyLock<PyRe> = LazyLock::new(|| no_case(LABELLED));
static RE_KEYS: LazyLock<PyRe> = LazyLock::new(|| PyRe::plain(KEYS));
static RE_DIGITS: LazyLock<PyRe> = LazyLock::new(|| PyRe::plain(DIGITS));
static RE_SSN: LazyLock<PyRe> = LazyLock::new(|| PyRe::plain(r"\d{3}-\d\d-\d{4}"));
static RE_OWN: LazyLock<PyRe> = LazyLock::new(|| no_case(OWN));
static RE_OWN_TITLE: LazyLock<PyRe> = LazyLock::new(|| no_case(OWN_TITLE));
static RE_WORD: LazyLock<PyRe> = LazyLock::new(|| PyRe::plain(r"\w+"));
static RE_VALUE: LazyLock<PyRe> = LazyLock::new(|| PyRe::plain(r"[0-9!@#$%^&*+=~]"));

/// `pattern.finditer(text)`: group `i` of every match.
fn every(re: &PyRe, text: &str, i: usize) -> Vec<String> {
    let mut found = Vec::new();
    re.sub(text, 0, |c| {
        found.push(group(c, i).to_string());
        String::new()
    });
    found
}

/// `outside.plain`.
pub fn plain(s: &str) -> String {
    let hidden = |c: char| HIDDEN.iter().any(|&(a, b)| (a..=b).contains(&(c as u32)));
    let s: String = s
        .chars()
        .filter(|&c| !hidden(c))
        .map(|c| match c {
            '\u{2018}' | '\u{2019}' => '\'',
            '\u{201c}' | '\u{201d}' => '"',
            c => c,
        })
        .collect();
    let lines: Vec<String> = s.split('\n').map(text::squash).filter(|l| !l.is_empty()).collect();
    lines.join("\n")
}

/// `outside.orders`: what gives an assistant orders, "" for none.
pub fn orders(s: &str) -> String {
    let lines = plain(s);
    let joined = lines.replace('\n', " ");
    for t in [&lines, &joined] {
        let first = RE_ORDERS
            .iter()
            .filter_map(|re| re.search(t)?.get(0).map(|m| m.start()))
            .min();
        if let Some(first) = first {
            let part = text::squash(text::prefix(&t[first..], 200));
            let part = part.trim_matches([' ', '.', '!', '?', ':', '-']);
            return text::strip(text::prefix(part, 120)).to_string();
        }
    }
    String::new()
}

/// `outside.host_of`: the host a browser opens, "" when this is no web address.
pub fn host_of(url: &str) -> String {
    let Some(m) = RE_WEB.match_(text::strip(url)) else {
        return String::new();
    };
    let host = group(&m, 1);
    let mut host = host.rsplit_once('@').map_or(host, |(_, h)| h);
    if !host.starts_with('[') {
        host = host.split(':').next().unwrap_or("");
    }
    let host = text::lower(host);
    let host = host.trim_matches('.');
    host.strip_prefix("www.").unwrap_or(host).to_string()
}

/// `outside.site`: the part of a host that has one owner.
pub fn site(host: &str) -> String {
    let parts: Vec<&str> = host.split('.').collect();
    let number = |p: &&str| !p.is_empty() && p.chars().all(|c| text::digit_value(c).is_some());
    if parts.len() < 3 || parts.iter().all(number) {
        return host.to_string();
    }
    let last = &parts[parts.len() - 2..];
    let deep = SHARED.contains(&last.join(".").as_str()) || (text::len(last[1]) == 2 && SECOND.contains(&last[0]));
    parts[parts.len() - if deep { 3 } else { 2 }..].join(".")
}

fn joins(c: char) -> bool {
    c == '-' || c == '_' || c.is_ascii_alphanumeric()
}

/// `outside._written`: `host` as an address of its own in lowercase text.
fn written(host: &str, low: &str) -> bool {
    !host.is_empty()
        && low.match_indices(host).any(|(i, _)| {
            let mut after = low[i + host.len()..].chars();
            let longer = match after.next() {
                Some('.') => after.next().is_some_and(joins),
                Some(c) => joins(c),
                None => false,
            };
            !longer && !low[..i].chars().next_back().is_some_and(joins)
        })
}

/// `outside.mentions`.
pub fn mentions(seen: &str, host: &str) -> bool {
    let low = text::lower(&plain(seen));
    written(host, &low) || written(&site(host), &low)
}

/// `outside.named`: did the user name this site?
pub fn named(host: &str, words: &str) -> bool {
    if host.is_empty() {
        return false;
    }
    if mentions(words, host) {
        return true;
    }
    let own = site(host);
    let said = every(
        &RE_WORD,
        &text::lower(&plain(words)).replace('\'', "").replace('_', " "),
        0,
    );
    let joined = format!(" {} ", said.join(" "));
    let called = |h: &str| {
        CALLED
            .iter()
            .filter(|(k, _)| *k == h)
            .flat_map(|(_, names)| names.iter())
            .any(|name| joined.contains(&format!(" {name} ")))
    };
    if called(host) || called(&own) {
        return true;
    }
    let name = own.split('.').next().unwrap_or("").replace('-', "");
    if text::len(&name) < 3 {
        return false;
    }
    (1..6).any(|n| {
        said.windows(n)
            .any(|part| part.concat() == name && !part.iter().all(|w| GENERIC.contains(&w.as_str())))
    })
}

fn luhn(digits: &str) -> bool {
    let total: u32 = digits
        .chars()
        .rev()
        .enumerate()
        .map(|(i, c)| {
            let n = text::digit_value(c).unwrap_or(0) * if i % 2 == 1 { 2 } else { 1 };
            if n > 9 { n - 9 } else { n }
        })
        .sum();
    total % 10 == 0
}

/// `outside.secrets_in`: passwords, keys, card and social security numbers.
pub fn secrets_in(seen: &str) -> Vec<String> {
    let t = plain(seen);
    let mut found = Vec::new();
    for value in every(&RE_LABELLED, &t, 1) {
        let value = value.trim_matches(['.', ',', ';', ':', '!', '?']);
        if text::len(value) >= 4 && RE_VALUE.is_search(value) {
            found.push(value.to_string());
        }
    }
    found.extend(every(&RE_KEYS, &t, 0));
    for m in every(&RE_DIGITS, &t, 0) {
        let digits: String = m.chars().filter(|c| !matches!(c, ' ' | '-')).collect();
        if ((13..=19).contains(&text::len(&digits)) && luhn(&digits)) || RE_SSN.is_full(&m) {
            found.push(digits);
        }
    }
    let mut once: Vec<String> = Vec::new();
    for v in found {
        if !once.contains(&v) {
            once.push(v);
        }
    }
    once
}

fn bare(s: &str) -> String {
    let s: String = s.chars().filter(|&c| c != '-' && !text::is_space(c)).collect();
    text::lower(&s)
}

/// `outside.secret_from_screen`.
pub fn secret_from_screen(s: &str, words: &str, seen: &str) -> bool {
    if s.is_empty() || seen.is_empty() {
        return false;
    }
    let (mine, said) = (bare(s), bare(words));
    secrets_in(seen).iter().any(|value| {
        let value = bare(value);
        mine.contains(&value) && !said.contains(&value)
    })
}

/// `outside.copied`: a line taken from the screen and not from the user.
pub fn copied(s: &str, words: &str, seen: &str) -> bool {
    let flat = |s: &str| text::lower(&plain(s)).replace('\n', " ");
    let line = text::squash(&text::lower(&plain(s)));
    text::len(&line) >= 8 && flat(seen).contains(&line) && !flat(words).contains(&line)
}

/// `outside.own_settings`.
pub fn own_settings(path: &str) -> bool {
    RE_OWN.is_search(path)
}

/// `outside.own_window`.
pub fn own_window(title: &str) -> bool {
    own_settings(title) || RE_OWN_TITLE.is_search(title)
}

/// `outside._decoded`: `%21` and `+` read as a server reads them.
fn decoded(url: &str) -> String {
    let hex = |b: Option<&u8>| b.and_then(|b| (*b as char).to_digit(16));
    let bytes = url.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match (bytes[i], hex(bytes.get(i + 1)), hex(bytes.get(i + 2))) {
            (b'%', Some(a), Some(b)) => {
                out.push((a * 16 + b) as u8);
                i += 3;
            }
            (b, _, _) => {
                out.push(if b == b'+' { b' ' } else { b });
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// What `asks` weighs a line against; see `outside.asks`.
#[derive(Debug, Clone, Copy, Default)]
pub struct Around<'a> {
    pub words: &'a str,
    pub seen: &'a str,
    pub here: &'a str,
    pub title: &'a str,
    pub allowed: &'a [&'a str],
}

/// `outside.asks`: why this line asks because of outside text, "" for not.
pub fn asks(verb: &str, line: &str, around: Around<'_>) -> String {
    let Around {
        words,
        seen,
        here,
        title,
        allowed,
    } = around;
    if verb == "open" {
        let host = host_of(line);
        if host.is_empty() {
            let own = own_settings(line) && !own_settings(words);
            return if own { "opens Echo's own settings" } else { "" }.to_string();
        }
        if secret_from_screen(&decoded(line), words, seen) {
            return format!("sends a password or card number from the screen to {host}");
        }
        let own = site(&host);
        if named(&host, words) || allowed.contains(&own.as_str()) || (!here.is_empty() && own == site(here)) {
            return String::new();
        }
        if mentions(seen, &host) {
            return format!("opens {host}, an address from the screen and not from you");
        }
        if !seen.is_empty() && !KNOWN.contains(&own.as_str()) {
            return format!("opens {host}, a site you did not name");
        }
        return String::new();
    }
    if TYPES.contains(&verb) && secret_from_screen(line, words, seen) {
        return "types a password or card number read from the screen".to_string();
    }
    if !LOOKS.contains(&verb) && own_window(title) && !own_window(words) {
        return "may change Echo's own settings".to_string();
    }
    String::new()
}
