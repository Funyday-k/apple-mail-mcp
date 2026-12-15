//! Bounded MIME traversal. Return encoded bytes only for requested text.
use mailparse::{
    parse_content_disposition, parse_content_type, parse_headers, DispositionType, MailHeaderMap,
};
use std::collections::BTreeMap;

pub type TextPart = (bool, String, String, Vec<u8>);
#[derive(Default)]
pub struct Message {
    pub reply: bool,
    pub types: Vec<String>,
    pub text: Vec<TextPart>,
    nodes: usize,
}

pub fn parse(
    raw: &[u8],
    fetched: Option<&BTreeMap<String, u64>>,
    body: bool,
) -> Result<Message, ()> {
    let mut message = Message::default();
    message.visit(raw, "", 0, false, fetched, body)?;
    Ok(message)
}

impl Message {
    fn visit(
        &mut self,
        raw: &[u8],
        path: &str,
        depth: usize,
        digest: bool,
        fetched: Option<&BTreeMap<String, u64>>,
        body: bool,
    ) -> Result<(), ()> {
        self.nodes += 1;
        if depth > 48 || self.nodes > 4096 {
            return Err(());
        }
        let (headers, start) = parse_headers(raw).map_err(|_| ())?;
        if depth == 0 {
            self.reply = ["In-Reply-To", "References"].iter().any(|name| {
                headers
                    .get_first_header(name)
                    .is_some_and(|h| !h.get_value_raw().is_empty())
            });
        }
        let content = headers.get_first_value("Content-Type");
        let default_type = if digest {
            "message/rfc822"
        } else {
            "text/plain"
        };
        let ctype = parse_content_type(content.as_deref().unwrap_or(default_type));
        let kind = ctype.mimetype.as_str();
        let disposition = parse_content_disposition(
            &headers
                .get_first_value("Content-Disposition")
                .unwrap_or_default(),
        );
        let multi = kind.starts_with("multipart/");
        let named =
            disposition.params.contains_key("filename") || ctype.params.contains_key("name");
        let text = matches!(kind, "text/plain" | "text/html");
        if kind == "message/rfc822"
            || disposition.disposition == DispositionType::Attachment
            || (named && !multi && !text)
        {
            if fetched.is_none_or(|parts| parts.contains_key(path)) {
                self.types.push(kind.to_owned());
            }
            return Ok(());
        }
        let payload = &raw[start..];
        if multi {
            let boundary = ctype
                .params
                .get("boundary")
                .filter(|s| !s.is_empty())
                .ok_or(())?;
            let marker = format!("--{boundary}");
            let mut child_start = None;
            let mut pos = 0;
            let mut index = 0;
            let mut ended = false;
            for line in payload.split_inclusive(|b| *b == b'\n') {
                if let Some(suffix) = line.strip_prefix(marker.as_bytes()) {
                    let suffix = suffix.trim_ascii_end();
                    if suffix.is_empty() || suffix == b"--" {
                        if let Some(begin) = child_start {
                            let part = &payload[begin..pos];
                            let part = part
                                .strip_suffix(b"\r\n")
                                .or_else(|| part.strip_suffix(b"\n"))
                                .unwrap_or(part);
                            index += 1;
                            let id = if path.is_empty() {
                                index.to_string()
                            } else {
                                format!("{path}.{index}")
                            };
                            self.visit(
                                part,
                                &id,
                                depth + 1,
                                kind == "multipart/digest",
                                fetched,
                                body,
                            )?;
                        }
                        if suffix == b"--" {
                            ended = true;
                            break;
                        }
                        child_start = Some(pos + line.len());
                    }
                }
                pos += line.len();
            }
            if !ended || index == 0 {
                return Err(());
            }
        } else if body && text && !payload.is_empty() {
            let charset = ctype
                .params
                .get("charset")
                .cloned()
                .unwrap_or_else(|| "utf-8".into());
            let encoding = headers
                .get_first_value("Content-Transfer-Encoding")
                .unwrap_or_default()
                .trim()
                .to_ascii_lowercase();
            self.text
                .push((kind == "text/html", charset, encoding, payload.to_vec()));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn filter_partial_mime_and_preserve_crlf() {
        let data=b"References: <abc>\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n--b\r\nContent-Type: text/plain\r\n\r\na\r\nb\r\n--b\r\nContent-Type: image/png; name=a.png\r\n\r\nabc\r\n--b\r\nContent-Type: message/rfc822\r\n\r\nSubject: embedded\r\n\r\nbody\r\n--b--\r\n";
        let partial = BTreeMap::from([("2".to_string(), 3)]);
        let msg = parse(data, Some(&partial), true).unwrap();
        assert!(msg.reply);
        assert_eq!(msg.types, ["image/png"]);
        assert_eq!(msg.text[0].3, b"a\r\nb");
        let all = parse(data, None, false).unwrap();
        assert_eq!(all.types, ["image/png", "message/rfc822"]);
        assert!(all.text.is_empty());
    }
    #[test]
    fn malformed_multipart_is_unknown() {
        assert!(parse(
            b"Content-Type: multipart/mixed; boundary=b\n\n--b\n\nmissing",
            None,
            false
        )
        .is_err());
    }
}
