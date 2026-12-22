//! Typing a command that starts another Freefall agent asks, and one that
//! also turns that agent's checks off is refused. Port of
//! `starts_freefall_agent`, `at_command_position` and `join_continuations`
//! in `freefall/safety/gate.py`, on the same patterns (`pypatterns.rs`).
//!
//! As in `deny.rs`, a search the engine gives up on is the strictest answer.

use std::sync::OnceLock;

use fancy_regex::{Error, Regex as Fancy, RegexBuilder};

use freefall_pycompat::pattern::{Flags, translate};
use freefall_pycompat::text::is_space;

use crate::deny::{BACKTRACK_LIMIT, normalize_for_deny};
use crate::pypatterns;
use crate::rules::{Action, LINE_BREAKS};

fn build(pattern: &str, ignore_case: bool, verbose: bool) -> Fancy {
    let flags = Flags {
        ignore_case,
        multiline: false,
        verbose,
        dotall: false,
    };
    RegexBuilder::new(&translate(pattern, flags))
        .backtrack_limit(BACKTRACK_LIMIT)
        .build()
        .expect("agent pattern compiles")
}

macro_rules! pattern {
    ($name:ident, $source:expr, $ignore_case:expr, $verbose:expr) => {
        fn $name() -> &'static Fancy {
            static RE: OnceLock<Fancy> = OnceLock::new();
            RE.get_or_init(|| build($source, $ignore_case, $verbose))
        }
    };
}

pattern!(agent_re, pypatterns::FREEFALL_AGENT, true, true);
pattern!(checks_off_re, pypatterns::CHECKS_OFF, true, false);
pattern!(quoted_re, pypatterns::QUOTED, false, false);
pattern!(command_end_re, pypatterns::COMMAND_END, false, false);
pattern!(continuation_re, pypatterns::CONTINUATION, false, false);

fn is_break(c: char) -> bool {
    LINE_BREAKS.contains(&c)
}

/// `text` with every match of `re` replaced by what `with` makes of it.
fn replace(re: &Fancy, text: &str, with: impl Fn(&str) -> String) -> Result<String, Error> {
    let mut out = String::with_capacity(text.len());
    let mut last = 0;
    for m in re.find_iter(text) {
        let m = m?;
        out.push_str(&text[last..m.start()]);
        out.push_str(&with(m.as_str()));
        last = m.end();
    }
    out.push_str(&text[last..]);
    Ok(out)
}

/// Python `join_continuations`: the text as the shell reads it after a
/// backslash before a line break, both gone (`su\` Return `do` is `sudo`).
/// None on an engine error.
pub fn join_continuations(text: &str) -> Option<String> {
    replace(continuation_re(), &text.replace("\\\r\n", ""), |_| String::new()).ok()
}

/// Python `at_command_position`: whether a shell starts a new command at the
/// byte offset `start`: at the start of the text or of a line, or after
/// `;` `&` `|` `$(`, also opening a subshell or backtick substitution there.
fn at_command_position(text: &str, start: usize) -> bool {
    let lead = |c: char| " \t'\"(`".contains(c) || is_space(c);
    let before = text[..start].trim_end_matches(lead);
    match before.chars().next_back() {
        None => return true,
        Some(c) if ";&|".contains(c) || is_break(c) => return true,
        Some('$') if text[before.len()..].starts_with('(') => return true,
        Some(_) => {}
    }
    text[before.len()..start].chars().any(is_break)
}

/// Whether the text runs a Freefall agent (`Confirm`), and with its checks
/// off (`Deny`), or the engine's error.
pub fn agent_search(text: &str) -> Result<Option<Action>, Error> {
    let join = |t: &str| replace(continuation_re(), t, |_| String::new());
    let mut readings = vec![join(text)?];
    let normalized = join(&normalize_for_deny(text))?;
    if normalized != readings[0] {
        readings.push(normalized);
    }
    let mut found = None;
    for t in &readings {
        // Separators inside quotes do not end the command. Each is one byte,
        // so offsets stay the same.
        let masked = replace(quoted_re(), t, |q| q.replace([';', '&', '|', '`', ')'], " "))?;
        for m in agent_re().find_iter(t) {
            let m = m?;
            let end = command_end_re()
                .find_from_pos(&masked, m.end())?
                .map_or(t.len(), |e| e.start());
            if at_command_position(t, m.start()) && checks_off_re().is_match(&t[m.end()..end])? {
                return Ok(Some(Action::Deny));
            }
            found = Some(Action::Confirm);
        }
    }
    Ok(found)
}

/// Python `starts_freefall_agent`: Deny when the text runs a Freefall agent
/// with its checks off, Confirm when it runs one at all, else None. A search
/// the engine gives up on denies.
pub fn starts_freefall_agent(text: &str) -> Option<Action> {
    agent_search(text).unwrap_or(Some(Action::Deny))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_run_asks_and_one_without_checks_is_refused() {
        for text in [
            "freefall run 'open Notes'",
            "cd x && python -m freefall run hi",
            "please type freefall run --yes-live x",
            "freefall run 'a; b' ; ls --yes",
        ] {
            assert_eq!(starts_freefall_agent(text), Some(Action::Confirm), "{text}");
        }
        for text in [
            "freefall run --live --yes-live 'open Notes'",
            "ls; uvx freefall run --no-confirm x",
            "$(freefall run --yes x)",
            "freefall run 'a; b' --yes",
            "echo hi\nfreefall connect --confirmations off",
            "freefall run \\\n--yes-live x",
        ] {
            assert_eq!(starts_freefall_agent(text), Some(Action::Deny), "{text}");
        }
        for text in ["", "freefall", "the freefall runs well", "freefall doctor"] {
            assert_eq!(starts_freefall_agent(text), None, "{text}");
        }
    }

    #[test]
    fn continued_lines_are_joined() {
        assert_eq!(join_continuations("su\\\ndo ls").as_deref(), Some("sudo ls"));
        assert_eq!(join_continuations("su\\\r\ndo ls").as_deref(), Some("sudo ls"));
        assert_eq!(join_continuations("a\\b").as_deref(), Some("a\\b"));
    }
}
