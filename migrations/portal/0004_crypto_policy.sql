CREATE TABLE IF NOT EXISTS crypto_policy (
 id smallint PRIMARY KEY CHECK(id=1),
 settings jsonb NOT NULL CHECK(jsonb_typeof(settings)='object'),
 revision bigint NOT NULL DEFAULT 1,
 updated timestamptz NOT NULL DEFAULT now(),
 actor text NOT NULL DEFAULT 'bootstrap'
);
GRANT SELECT, INSERT, UPDATE ON crypto_policy TO root;
GRANT SELECT ON crypto_policy TO "cube-policy";
