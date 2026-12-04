-- 成组盲测：一个盲测组绑定一个观测批次，组内各窗长共用同一批盲测行程。
CREATE TABLE blind_groups (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    name text NOT NULL,
    state text NOT NULL DEFAULT 'sealed' CHECK (state IN ('sealed','unsealed')),
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    unsealed_at timestamptz,
    UNIQUE (dataset_id, name)
);

-- 行程批：批号只是标签，身份由盲测留出（holdout）行程的集合决定。
CREATE TABLE stroke_batches (
    id uuid PRIMARY KEY,
    group_id uuid NOT NULL REFERENCES blind_groups(id),
    ordinal integer NOT NULL,
    holdout_cycles jsonb NOT NULL CHECK (jsonb_typeof(holdout_cycles) = 'array'),
    published boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (group_id, ordinal)
);

-- 同一组内相同的留出行程集合即同一批，换批号也算原行程。
CREATE UNIQUE INDEX stroke_batches_identity
    ON stroke_batches (group_id, md5(holdout_cycles::text));

CREATE TABLE blind_registrations (
    id uuid PRIMARY KEY,
    group_id uuid NOT NULL REFERENCES blind_groups(id),
    batch_id uuid NOT NULL REFERENCES stroke_batches(id),
    window_samples integer NOT NULL CHECK (window_samples BETWEEN 5 AND 8),
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued','running','succeeded','failed')),
    attempts integer NOT NULL DEFAULT 0,
    claim_token uuid,
    lease_until timestamptz,
    report jsonb,
    failure text,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (group_id, window_samples),
    CHECK ((state='running') = (lease_until IS NOT NULL AND claim_token IS NOT NULL)),
    CHECK ((state='succeeded') = (report IS NOT NULL)),
    CHECK ((state='failed') = (failure IS NOT NULL)),
    CHECK ((state IN ('succeeded','failed')) = (finished_at IS NOT NULL))
);

CREATE INDEX blind_dispatch ON blind_registrations (state, created_at, id)
    WHERE state IN ('queued','running');
