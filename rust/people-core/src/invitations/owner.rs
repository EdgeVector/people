use super::*;

fn waiting(s: &Value) -> bool {
    s["resumeAt"].as_i64().is_some_and(|at| now_ms() < at)
}

fn grant_parameters(i: &Value, claim: &Value) -> Result<Value> {
    Ok(json!({
        "database": i["databaseId"], "grantee": checked_hex(claim, "nodeKey")?,
        "role": i["role"], "until_ms": i["expiresAt"],
        "period_ms": period(i)?, "renew_until_ms": i["expiresAt"]
    }))
}

impl Service<'_> {
    pub(super) fn coordinator(&self, s: &Value) -> Result<()> {
        let identity = self.identity()?;
        let i = &s["invite"];
        ensure!(
            identity["node_key"] == i["publisher"]
                && identity["device_id"] == i["deviceId"]
                && identity["environment"] == i["environment"],
            "this invitation belongs to another publisher device or environment"
        );
        Ok(())
    }
    pub(super) fn prepare(&self, s: &mut Value) -> Result<()> {
        self.coordinator(s)?;
        if expired(&s["invite"])? {
            s["status"] = json!("expired")
        } else {
            self.register(&s["invite"])?;
            s["status"] = json!("open");
            clear(s, &["error", "failure", "resumeAt"]);
        }
        self.journal.save(s)
    }
    pub(super) fn process_owner(&self, s: &mut Value) -> Result<()> {
        self.coordinator(s)?;
        if s["status"] == "cancelled" {
            return self.respond(s, true);
        }
        if s["status"] == "preparing" {
            if waiting(s) {
                return Ok(());
            }
            self.prepare(s)?;
        }
        if s["status"] == "open" {
            self.bind(s)?
        }
        if matches!(string(s, "status")?, "bound" | "publishing") && !waiting(s) {
            if s.get("grantAck").is_none() {
                self.grant_invitation(s)?
            }
            if expired(&s["invite"])? {
                s["status"] = json!("expired");
                return self.journal.save(s);
            }
            if s["publicationConfirmed"] != true && !self.confirm_publication(s)? {
                return Ok(());
            }
            self.respond(s, false)?;
        }
        Ok(())
    }
    fn received(&self, s: &Value) -> Result<Option<(Value, String)>> {
        let i = &s["invite"];
        let Some(obj) = self.fetch(i, "requestAddress")? else {
            return Ok(None);
        };
        let (signer, request) = self.open(REQUEST, &obj, &i["requestAddress"])?;
        check_request(s, &signer, &request)?;
        ensure!(
            i["publisher"] != signer,
            "the publisher cannot claim its own invitation"
        );
        Ok(Some((request, sha(&obj))))
    }
    fn bind(&self, s: &mut Value) -> Result<()> {
        if expired(&s["invite"])? {
            s["status"] = json!("expired");
            return self.journal.save(s);
        }
        let Some((claim, hash)) = self.received(s)? else {
            return Ok(());
        };
        // The deadline applies at binding, even if fetching began before expiry.
        let i = &s["invite"];
        if expired(i)? {
            s["status"] = json!("expired")
        } else {
            let parameters = grant_parameters(i, &claim)?;
            s["claim"] = claim;
            s["claimHash"] = json!(hash);
            s["grantParameters"] = parameters;
            s["status"] = json!("bound");
        }
        // Flush the winner before issuing a grant. Replay must use this same body.
        self.journal.save(s)
    }
    fn grant_invitation(&self, s: &mut Value) -> Result<()> {
        let i = &s["invite"];
        let mut params = s["grantParameters"].clone();
        ensure!(
            params == grant_parameters(i, &s["claim"])?,
            "grant parameters differ from the bound invitation"
        );
        params["request_id"] = json!(format!("people-invite:{}", checked_hex(i, "inviteId")?));
        let mut ack = self.db("grant", params)?;
        let fields = ack.as_object_mut().context("invalid native grant")?;
        for (from, to) in [
            ("database_id", "databaseId"),
            ("writer_seq", "writerSeq"),
            ("entry_hash", "entryHash"),
        ] {
            let value = fields.remove(from).context("missing grant receipt field")?;
            fields.insert(to.into(), value);
        }
        checked_hex(&ack, "entryHash")?;
        ensure!(
            ack["databaseId"] == i["databaseId"]
                && ack["role"] == i["role"]
                && ack["until_ms"] == i["expiresAt"]
                && ack["writerSeq"].as_u64().is_some_and(|n| n > 0),
            "native grant acknowledgement differs from the bound invitation"
        );
        s["grantAck"] = ack;
        s["status"] = json!("publishing");
        clear(s, &["error", "diagnostic", "resumeAt"]);
        self.journal.save(s)
    }
    fn confirm_publication(&self, s: &mut Value) -> Result<bool> {
        let ack = &s["grantAck"];
        let database = &s["invite"]["databaseId"];
        let p = self.db(
            "publication_status",
            json!({
                "database": database, "entry_hash": ack["entryHash"], "writer_seq": ack["writerSeq"]
            }),
        )?;
        ensure!(
            p["database_id"] == *database
                && p["entry_hash"] == ack["entryHash"]
                && p["writer_seq"] == ack["writerSeq"]
                && matches!(p["status"].as_str(), Some("pending" | "published")),
            "native publication status differs from the exact invitation grant"
        );
        if p["status"] == "pending" {
            if s.get("error").is_some() || s.get("resumeAt").is_some() {
                clear(s, &["error", "diagnostic", "resumeAt"]);
                self.journal.save(s)?;
            }
            return Ok(false);
        }
        s["publicationConfirmed"] = json!(true);
        self.journal.save(s)?;
        Ok(true)
    }
    fn respond(&self, s: &mut Value, cancelled: bool) -> Result<()> {
        if s.get("responseObject").is_none() {
            let claim = if cancelled {
                let Some((request, _)) = self.received(s)? else {
                    return Ok(());
                };
                request
            } else {
                s["claim"].clone()
            };
            let i = &s["invite"];
            let mut response = json!({
                "version": 1, "inviteId": i["inviteId"],
                "inviteHash": sha(string(s, "statement")?),
                "requestId": claim["requestId"], "recipient": claim["nodeKey"],
                "databaseId": i["databaseId"], "role": i["role"], "expiresAt": i["expiresAt"]
            });
            if cancelled {
                response["status"] = json!("cancelled")
            } else {
                let reply = self.db("share_link", json!({"database":i["databaseId"]}))?;
                ensure!(
                    reply["link"]
                        .as_str()
                        .is_some_and(|l| l.starts_with("lastdb-read-v1.")),
                    "LastDB returned invalid join material"
                );
                response["grant"] = s["grantAck"].clone();
                response["link"] = reply["link"].clone();
            }
            s["responseObject"] = self.seal(
                ACCEPT,
                &response,
                &claim["encryptionKey"],
                &i["responseAddress"],
            )?;
            // Upload is write-once, so retries must reuse the identical ciphertext.
            self.journal.save(s)?;
        }
        self.upload(s, "responseObject")?;
        if cancelled {
            s["cancellationDelivered"] = json!(true)
        } else {
            s["status"] = json!("complete");
            clear(s, &["error"])
        }
        self.journal.save(s)
    }
}
