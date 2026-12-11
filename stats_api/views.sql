-- ZeroSpace Official Stats API — Reusable Curated DuckDB Views
-- Bakes in all 6 verified Round 1C schema fixes once for every downstream product.
--
-- Dependency annotations (`-- @view: <name>` / `-- @requires: t1, t2`) are parsed by
-- `stats_api/db.py` so views whose raw Parquet tables are not yet synced locally
-- (e.g. `raw_unit_stats` / `raw_unit_kill_totals` before `--tier full`) are skipped
-- cleanly and activate automatically once those tables exist on disk.

-- @view: v_leaderboard_clean
-- @requires: raw_leaderboard_snapshots
CREATE OR REPLACE VIEW v_leaderboard_clean AS
SELECT
    board_key,
    CASE
        WHEN board_name IS NOT NULL AND TRIM(board_name) != '' THEN
            CASE TRIM(board_name)
                WHEN 'Ranked 1v AI' THEN 'Ranked vs AI'
                WHEN 'Ranked 2v AI' THEN 'Ranked 2v2 vs AI'
                ELSE TRIM(board_name)
            END
        WHEN board_key = 'Ldr_Coop_DailyStreak_s2' THEN 'Daily Battle Streak (S2)'
        WHEN board_key = 'Ldr_Coop_InfluenceEarned_s2' THEN 'Galactic Influence Earned (S2)'
        WHEN board_key = 'Ldr_Coop_Victories_s2' THEN 'Co-op Victories (S2)'
        WHEN board_key = 'Ldr_Coop_PlanetsConquered_s2' THEN 'Planets Conquered (S2)'
        ELSE board_key
    END AS board_name,
    day_start,
    generated_at,
    rank,
    player_key,
    score
FROM raw_leaderboard_snapshots;

-- @view: v_top100_1v1_tiers
-- @requires: raw_leaderboard_snapshots
CREATE OR REPLACE VIEW v_top100_1v1_tiers AS
WITH ranked AS (
    SELECT
        player_key,
        rank,
        score,
        day_start,
        ROW_NUMBER() OVER (PARTITION BY player_key ORDER BY day_start DESC, generated_at DESC) AS rn_latest
    FROM raw_leaderboard_snapshots
    WHERE board_key = 'Ldr_MMR_1v1'
      AND player_key IS NOT NULL
),
agg AS (
    SELECT
        player_key,
        MIN(rank) AS best_rank,
        MAX(score) AS peak_mmr,
        MAX(CASE WHEN rn_latest = 1 THEN rank END) AS latest_rank,
        MAX(CASE WHEN rn_latest = 1 THEN score END) AS latest_mmr,
        MIN(day_start) AS first_top100_day,
        MAX(day_start) AS last_top100_day,
        COUNT(*) AS days_in_top100
    FROM ranked
    GROUP BY player_key
)
SELECT
    player_key,
    best_rank,
    latest_rank,
    peak_mmr,
    latest_mmr,
    first_top100_day,
    last_top100_day,
    days_in_top100,
    CASE
        WHEN best_rank <= 10 THEN 'Top-10'
        WHEN best_rank <= 25 THEN 'Top-25'
        WHEN best_rank <= 50 THEN 'Top-50'
        WHEN best_rank <= 100 THEN 'Top-100'
        ELSE 'Unranked'
    END AS tier_bucket
FROM agg;

-- @view: v_pvp_1v1
-- @requires: raw_matches, raw_match_players, raw_match_history, dim_factions, dim_subfactions, v_top100_1v1_tiers
CREATE OR REPLACE VIEW v_pvp_1v1 AS
SELECT
    m.match_key,
    mp.player_key,
    m.played_on,
    mh.started_at,
    mh.ended_at,
    mh.duration_seconds,
    m.map_name,
    m.buildversion,
    mh.dedicated,
    mh.team,
    mh.slot,
    mh.won AS won,
    mh.mmr_delta,
    mh.replay_available,
    COALESCE(
        df.canonical_faction,
        CASE
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 8589934592) != 0 THEN 'Grell'
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 17179869184) != 0 THEN 'Protectorate'
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 34359738368) != 0 THEN 'Legion'
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 68719476736) != 0 THEN 'Xol'
            ELSE 'Unknown'
        END
    ) AS faction,
    COALESCE(ds.canonical_subfaction, 'Unknown') AS subfaction,
    mp.faction AS raw_faction,
    mp.subfaction AS raw_subfaction,
    mh.faction_flags,
    COALESCE(t100.tier_bucket, 'Unranked') AS tier_bucket,
    t100.best_rank,
    t100.peak_mmr,
    mp.surrendered,
    mp.apm,
    mp.supplyproduced,
    mp.supplylost,
    mp.mineralscollected,
    mp.fluxcollected,
    mp.mineralsspent,
    mp.fluxspent,
    mp.buildingsconstructed,
    mp.upgradesresearched,
    mp.maxarmystrength,
    mp.maxarmysupply,
    mp.playerlevel,
    mp.numtalents
FROM raw_matches m
JOIN raw_match_players mp
    ON m.match_key = mp.match_key
JOIN raw_match_history mh
    ON mp.match_key = mh.match_key
   AND mp.player_key = mh.player_key
LEFT JOIN dim_factions df
    ON LOWER(TRIM(COALESCE(mp.faction, ''))) = df.raw_faction_lower
LEFT JOIN dim_subfactions ds
    ON LOWER(TRIM(COALESCE(mp.subfaction, ''))) = ds.raw_subfaction_lower
LEFT JOIN v_top100_1v1_tiers t100
    ON mp.player_key = t100.player_key
WHERE m.ismatchmadegame = TRUE
  AND m.isvsai = FALSE
  AND m.ismmogame = FALSE
  AND m.iscampaigngame = FALSE
  AND m.iscustomgame = FALSE
  AND m.numberofrealplayers = 2
  AND mp.isai = FALSE
  AND mp.player_key IS NOT NULL
  AND mh.game_mode = '1v1'
  AND mh.duration_seconds >= 180;

-- @view: v_custom_2p
-- @requires: raw_matches, raw_match_players, raw_match_history, dim_factions, dim_subfactions, v_top100_1v1_tiers
CREATE OR REPLACE VIEW v_custom_2p AS
WITH valid_custom_matches AS (
    SELECT m.match_key
    FROM raw_matches m
    JOIN raw_match_players mp
        ON m.match_key = mp.match_key
    WHERE m.iscustomgame = TRUE
      AND m.numberofrealplayers = 2
      AND m.isvsai = FALSE
      AND m.ismmogame = FALSE
      AND m.iscampaigngame = FALSE
      AND mp.isai = FALSE
      AND mp.player_key IS NOT NULL
    GROUP BY m.match_key
    HAVING COUNT(DISTINCT mp.player_key) = 2
       AND COUNT(DISTINCT mp.teamid) = 2
)
SELECT
    m.match_key,
    mp.player_key,
    m.played_on,
    mh.started_at,
    mh.ended_at,
    mh.duration_seconds,
    m.map_name,
    m.buildversion,
    mh.dedicated,
    mh.team,
    mh.slot,
    mh.won AS won,
    mh.replay_available,
    COALESCE(
        df.canonical_faction,
        CASE
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 8589934592) != 0 THEN 'Grell'
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 17179869184) != 0 THEN 'Protectorate'
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 34359738368) != 0 THEN 'Legion'
            WHEN (TRY_CAST(mh.faction_flags AS BIGINT) & 68719476736) != 0 THEN 'Xol'
            ELSE 'Unknown'
        END
    ) AS faction,
    COALESCE(ds.canonical_subfaction, 'Unknown') AS subfaction,
    mp.faction AS raw_faction,
    mp.subfaction AS raw_subfaction,
    COALESCE(t100.tier_bucket, 'Unranked') AS tier_bucket,
    t100.best_rank,
    t100.peak_mmr,
    mp.surrendered,
    mp.apm,
    mp.supplyproduced,
    mp.supplylost,
    mp.mineralscollected,
    mp.fluxcollected,
    mp.mineralsspent,
    mp.fluxspent,
    mp.buildingsconstructed,
    mp.upgradesresearched,
    mp.maxarmystrength,
    mp.maxarmysupply,
    mp.playerlevel,
    mp.numtalents
FROM valid_custom_matches vc
JOIN raw_matches m
    ON vc.match_key = m.match_key
JOIN raw_match_players mp
    ON m.match_key = mp.match_key
JOIN raw_match_history mh
    ON mp.match_key = mh.match_key
   AND mp.player_key = mh.player_key
LEFT JOIN dim_factions df
    ON LOWER(TRIM(COALESCE(mp.faction, ''))) = df.raw_faction_lower
LEFT JOIN dim_subfactions ds
    ON LOWER(TRIM(COALESCE(mp.subfaction, ''))) = ds.raw_subfaction_lower
LEFT JOIN v_top100_1v1_tiers t100
    ON mp.player_key = t100.player_key
WHERE mp.isai = FALSE
  AND mp.player_key IS NOT NULL
  AND mh.duration_seconds >= 180;

-- @view: v_charts_clean
-- @requires: raw_match_charts
CREATE OR REPLACE VIEW v_charts_clean AS
SELECT
    match_key,
    series,
    player_key,
    team,
    human,
    seconds,
    -- NOTE: broken `army_value` is intentionally excluded (omits Legion infantry & counts Grell eggs).
    army_vitals,
    supply,
    xp_gathered,
    xp_towers,
    scrap_income,
    flux_income,
    resources_banked,
    flux_banked,
    resources_gathered,
    resources_banked / GREATEST(COALESCE(scrap_income, 0.0) / 60.0, 4.0) AS hex_float_sec,
    flux_banked / GREATEST(COALESCE(flux_income, 0.0) / 60.0, 1.5) AS flux_float_sec
FROM raw_match_charts
WHERE player_key IS NOT NULL;

-- @view: v_fps_clean
-- @requires: raw_player_performance, raw_matches
CREATE OR REPLACE VIEW v_fps_clean AS
SELECT
    pp.match_key,
    pp.player_key,
    m.played_on,
    m.map_name,
    m.buildversion,
    m.numberofrealplayers,
    m.ismatchmadegame,
    m.iscustomgame,
    m.ismmogame,
    m.iscampaigngame,
    m.isvsai,
    pp.medianfps10,
    pp.avgfps10,
    pp.maxfps10,
    pp.gpuboundpct10,
    pp.medianfps10plus,
    pp.avgfps10plus,
    pp.maxfps10plus,
    pp.gpuboundpct10plus,
    (pp.medianfps10 - pp.medianfps10plus) AS fps_drop_10_to_10plus
FROM raw_player_performance pp
LEFT JOIN raw_matches m
    ON pp.match_key = m.match_key
WHERE pp.medianfps10 > 0
  AND pp.medianfps10plus > 0;

-- @view: v_player_alliances_clean
-- @requires: raw_planet_influence
CREATE OR REPLACE VIEW v_player_alliances_clean AS
WITH ranked AS (
    SELECT
        player_key,
        world_id,
        alliance_id,
        updated_at,
        ROW_NUMBER() OVER (
            PARTITION BY player_key, world_id
            ORDER BY updated_at DESC, all_time_influence DESC
        ) AS rn
    FROM raw_planet_influence
    WHERE player_key IS NOT NULL
      AND alliance_id IS NOT NULL
)
SELECT
    player_key,
    world_id,
    alliance_id,
    updated_at AS alliance_seen_at
FROM ranked
WHERE rn = 1;

-- @view: v_coop_item_instances_clean
-- @requires: raw_coop_item_instances
CREATE OR REPLACE VIEW v_coop_item_instances_clean AS
SELECT
    player_key,
    item_type_id,
    world_id,
    instance_id,
    level,
    charges,
    cheat,
    updated_at
FROM raw_coop_item_instances
WHERE COALESCE(cheat, FALSE) = FALSE;

-- @view: v_coop_matches_clean
-- @requires: raw_match_history, dim_commanders, v_player_alliances_clean
CREATE OR REPLACE VIEW v_coop_matches_clean AS
WITH latest_alliance AS (
    SELECT
        player_key,
        ARG_MAX(alliance_id, alliance_seen_at) AS alliance_id
    FROM v_player_alliances_clean
    GROUP BY player_key
)
SELECT
    mh.match_key,
    mh.player_key,
    mh.map_name,
    mh.started_at,
    mh.ended_at,
    mh.duration_seconds,
    mh.game_mode,
    mh.won,
    mh.human_players,
    mh.ai_players,
    mh.commander_id,
    COALESCE(dc.commander_name, 'Commander #' || CAST(mh.commander_id AS VARCHAR)) AS commander_name,
    dc.faction AS commander_faction,
    la.alliance_id,
    mh.faction_xp,
    mh.influence_xp,
    mh.mastery_xp,
    mh.faction_level_after
FROM raw_match_history mh
LEFT JOIN dim_commanders dc
    ON mh.commander_id = dc.commander_id
LEFT JOIN latest_alliance la
    ON mh.player_key = la.player_key
WHERE mh.mmo = TRUE
   OR mh.game_mode = 'mmo';

-- @view: v_coop_clean
-- @requires: raw_coop_loadout_items, raw_coop_item_instances, dim_commanders, v_player_alliances_clean
CREATE OR REPLACE VIEW v_coop_clean AS
WITH clean_instances AS (
    SELECT
        player_key,
        world_id,
        item_type_id,
        MAX(level) AS max_item_level,
        SUM(charges) AS total_charges,
        COUNT(*) AS clean_instance_count,
        MAX(updated_at) AS instance_updated_at
    FROM raw_coop_item_instances
    WHERE COALESCE(cheat, FALSE) = FALSE
    GROUP BY player_key, world_id, item_type_id
),
cheat_only AS (
    SELECT
        player_key,
        world_id,
        item_type_id
    FROM raw_coop_item_instances
    GROUP BY player_key, world_id, item_type_id
    HAVING BOOL_AND(COALESCE(cheat, FALSE)) = TRUE
)
SELECT
    li.player_key,
    li.world_id,
    li.commander_id,
    COALESCE(dc.commander_name, 'Commander #' || CAST(li.commander_id AS VARCHAR)) AS commander_name,
    dc.faction AS commander_faction,
    pa.alliance_id,
    li.slot_group,
    li.position,
    li.item_type_id,
    ci.max_item_level,
    ci.total_charges,
    COALESCE(ci.clean_instance_count, 0) AS clean_instance_count,
    li.updated_at
FROM raw_coop_loadout_items li
LEFT JOIN dim_commanders dc
    ON li.commander_id = dc.commander_id
LEFT JOIN clean_instances ci
    ON li.player_key = ci.player_key
   AND li.world_id = ci.world_id
   AND li.item_type_id = ci.item_type_id
LEFT JOIN cheat_only co
    ON li.player_key = co.player_key
   AND li.world_id = co.world_id
   AND li.item_type_id = co.item_type_id
LEFT JOIN v_player_alliances_clean pa
    ON li.player_key = pa.player_key
   AND li.world_id = pa.world_id
WHERE co.player_key IS NULL;

-- @view: v_match_chart_units_clean
-- @requires: raw_match_chart_units, dim_unit_aliases, dim_units
CREATE OR REPLACE VIEW v_match_chart_units_clean AS
WITH cleaned AS (
    SELECT
        match_key,
        series,
        player_key,
        TRIM(REPLACE(unit, CHR(160), ' ')) AS trimmed_unit,
        LOWER(TRIM(REPLACE(unit, CHR(160), ' '))) AS trimmed_unit_lower,
        damage,
        absorbed,
        kills,
        created,
        lost
    FROM raw_match_chart_units
    WHERE player_key IS NOT NULL
      AND unit IS NOT NULL
      AND TRIM(REPLACE(unit, CHR(160), ' ')) != ''
)
SELECT
    c.match_key,
    c.series,
    c.player_key,
    c.trimmed_unit AS raw_unit,
    COALESCE(a.canonical_name, c.trimmed_unit) AS canonical_name,
    a.blueprint_id_24,
    du.race,
    du.subfaction,
    du.unit_class,
    COALESCE(du.hexite_cost, 0.0) AS hexite_cost,
    COALESCE(du.flux_cost, 0.0) AS flux_cost,
    COALESCE(du.total_cost, 0.0) AS total_cost,
    COALESCE(du.supply, 0.0) AS supply,
    COALESCE(du.is_free_spawn, FALSE) AS is_free_spawn,
    c.damage,
    c.absorbed,
    c.kills,
    c.created,
    c.lost,
    c.created * COALESCE(du.total_cost, 0.0) AS estimated_created_cost,
    c.lost * COALESCE(du.total_cost, 0.0) AS estimated_lost_cost
FROM cleaned c
LEFT JOIN dim_unit_aliases a
    ON c.trimmed_unit_lower = a.raw_name_lower
LEFT JOIN dim_units du
    ON a.blueprint_id_24 = du.blueprint_id_24
   AND a.blueprint_id_24 != '';

-- @view: v_unit_stats_clean
-- @requires: raw_unit_stats, raw_match_chart_units, dim_unit_aliases, dim_units
CREATE OR REPLACE VIEW v_unit_stats_clean AS
WITH us AS (
    SELECT
        match_key,
        player_key,
        unittypeid,
        SUM(totalweapondamage) AS total_dmg,
        SUM(totalnonweapondamage) AS spell_dmg,
        SUM(totalweapondamage - totalnonweapondamage) AS auto_dmg,
        SUM(totalabsorbeddamage) AS absorbed_dmg,
        SUM(totalhealeddamage) AS healed_dmg,
        MIN(gametimeinseconds) AS first_active_sec,
        MAX(gametimeinseconds) AS last_active_sec,
        COUNT(*) AS tick_count
    FROM raw_unit_stats
    WHERE unittypeid IS NOT NULL
      AND unittypeid != 'Total'
      AND player_key IS NOT NULL
    GROUP BY match_key, player_key, unittypeid
),
mcu AS (
    SELECT
        match_key,
        player_key,
        blueprint_id_24 AS unittypeid,
        SUM(created) AS units_created,
        SUM(lost) AS units_lost,
        SUM(kills) AS chart_kills,
        SUM(damage) AS chart_damage
    FROM v_match_chart_units_clean
    WHERE blueprint_id_24 IS NOT NULL
      AND blueprint_id_24 != ''
    GROUP BY match_key, player_key, blueprint_id_24
)
SELECT
    us.match_key,
    us.player_key,
    us.unittypeid,
    COALESCE(du.canonical_name, us.unittypeid) AS canonical_name,
    du.race,
    du.subfaction,
    du.unit_class,
    COALESCE(du.is_free_spawn, FALSE) AS is_free_spawn,
    COALESCE(du.hexite_cost, 0.0) AS hexite_cost,
    COALESCE(du.flux_cost, 0.0) AS flux_cost,
    COALESCE(du.total_cost, 0.0) AS total_cost,
    COALESCE(du.supply, 0.0) AS supply,
    us.total_dmg,
    us.spell_dmg,
    us.auto_dmg,
    us.absorbed_dmg,
    us.healed_dmg,
    us.first_active_sec,
    us.last_active_sec,
    us.tick_count,
    mcu.units_created,
    mcu.units_lost,
    mcu.chart_kills,
    mcu.chart_damage,
    mcu.units_created * COALESCE(du.total_cost, 0.0) AS estimated_total_cost,
    (us.total_dmg + us.healed_dmg) / NULLIF(mcu.units_created * COALESCE(du.total_cost, 0.0), 0.0) AS payoff_per_resource,
    100.0 * us.spell_dmg / NULLIF(us.total_dmg, 0.0) AS spell_share_pct
FROM us
LEFT JOIN mcu
    ON us.match_key = mcu.match_key
   AND us.player_key = mcu.player_key
   AND us.unittypeid = mcu.unittypeid
LEFT JOIN dim_units du
    ON us.unittypeid = du.blueprint_id_24;

-- @view: v_unit_kills_clean
-- @requires: raw_unit_kill_totals, dim_units
CREATE OR REPLACE VIEW v_unit_kills_clean AS
SELECT
    k.match_key,
    k.killer_player_key,
    k.victim_player_key,
    CASE
        WHEN k.gametimeinseconds < 300 THEN '0-5m'
        WHEN k.gametimeinseconds < 600 THEN '5-10m'
        ELSE '10m+'
    END AS phase,
    k.killingunittypeid AS killer_unittypeid,
    COALESCE(dk.canonical_name, k.killingunittypeid) AS killer_name,
    dk.race AS killer_race,
    k.killedunittypeid AS victim_unittypeid,
    COALESCE(dv.canonical_name, k.killedunittypeid) AS victim_name,
    dv.race AS victim_race,
    COALESCE(dv.is_free_spawn, FALSE) AS victim_is_free_spawn,
    SUM(k.killcount) AS raw_kills,
    SUM(CASE WHEN NOT COALESCE(dv.is_free_spawn, FALSE) THEN k.killcount ELSE 0 END) AS real_unit_kills,
    SUM(k.killcount * COALESCE(dv.total_cost, 0.0)) AS economic_kill_value,
    SUM(k.killcount * COALESCE(dv.supply, 0.0)) AS supply_destroyed
FROM raw_unit_kill_totals k
LEFT JOIN dim_units dk
    ON k.killingunittypeid = dk.blueprint_id_24
LEFT JOIN dim_units dv
    ON k.killedunittypeid = dv.blueprint_id_24
WHERE k.killer_player_key IS NOT NULL
  AND k.victim_player_key IS NOT NULL
  AND k.killer_player_key != k.victim_player_key
GROUP BY
    k.match_key,
    k.killer_player_key,
    k.victim_player_key,
    phase,
    k.killingunittypeid,
    killer_name,
    dk.race,
    k.killedunittypeid,
    victim_name,
    dv.race,
    victim_is_free_spawn;
