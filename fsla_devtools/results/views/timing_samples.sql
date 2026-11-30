-- Every timed call of every stored timing session, in the order taken: one row per sample, with its member's label,
-- arm and cell (`timing_members`), the round and rep it was timed in, its position in that rep's random order, the
-- process of its bundle that ran it (0 in a sample older than the pooling), and its milliseconds. Samples compare only
-- within one session (`target`, `run`).
CREATE VIEW timing_samples AS
SELECT m.target, m.key, m.utc, m.run, m.session, m.member, m.label, m.arm, m.cell, m.level, m.git_sha,
       m.diff_sha256,
       json_extract(x.value, '$.round') AS round,
       json_extract(x.value, '$.rep') AS rep,
       json_extract(x.value, '$.position') AS position,
       COALESCE(json_extract(x.value, '$.process'), 0) AS process,
       json_extract(x.value, '$.ms') AS ms
FROM timing_members m JOIN samples s ON s.label = m.target AND s.run = m.run, json_each(s.output, '$.samples') x
WHERE json_extract(x.value, '$.member') = m.member;
