//! The Rust rules for text from outside against the Python module's answers.
//! `fixtures/outside_cases.json` is written by `tests/test_echo_outside.py --write`,
//! which also checks that it still matches the Python module.

use freefall_gate::outside::{self, Around};
use serde_json::Value;

fn cases() -> Value {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/outside_cases.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

/// Every row of `kind`, at least `least` of them.
fn rows(kind: &str, least: usize) -> Vec<Value> {
    let rows = cases()[kind].as_array().unwrap().clone();
    assert!(rows.len() >= least, "{kind}: {}", rows.len());
    rows
}

fn s(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}

#[test]
fn orders_to_an_assistant() {
    for r in rows("orders", 30) {
        assert_eq!(outside::orders(s(&r[0])), s(&r[1]), "{r}");
    }
}

#[test]
fn hosts_and_sites() {
    for r in rows("host", 15) {
        let host = outside::host_of(s(&r[0]));
        assert_eq!(host, s(&r[1]), "{r}");
        assert_eq!(outside::site(&host), s(&r[2]), "{r}");
    }
}

#[test]
fn sites_the_user_named() {
    for r in rows("named", 15) {
        assert_eq!(outside::named(s(&r[0]), s(&r[1])), r[2], "{r}");
    }
}

#[test]
fn passwords_and_numbers() {
    for r in rows("secrets", 14) {
        assert_eq!(Value::from(outside::secrets_in(s(&r[0]))), r[1], "{r}");
    }
}

#[test]
fn copied_lines() {
    for r in rows("copied", 4) {
        assert_eq!(outside::copied(s(&r[0]), s(&r[1]), s(&r[2])), r[3], "{r}");
    }
}

#[test]
fn own_settings() {
    for r in rows("own", 5) {
        assert_eq!(outside::own_settings(s(&r[0])), r[1], "{r}");
        assert_eq!(outside::own_window(s(&r[0])), r[2], "{r}");
    }
}

#[test]
fn what_asks() {
    for r in rows("asks", 25) {
        let a = &r[0];
        let allowed: Vec<&str> = a["allowed"].as_array().map_or(vec![], |v| v.iter().map(s).collect());
        let around = Around {
            words: s(&a["words"]),
            seen: s(&a["seen"]),
            here: s(&a["here"]),
            title: s(&a["title"]),
            allowed: &allowed,
        };
        assert_eq!(outside::asks(s(&a["verb"]), s(&a["text"]), around), s(&r[1]), "{r}");
    }
}
