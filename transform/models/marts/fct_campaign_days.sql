{{
    config(
        partition_by=({'field': 'day', 'data_type': 'date'} if target.type == 'bigquery' else none),
        cluster_by=(['client_id', 'platform'] if target.type == 'bigquery' else none),
    )
}}

-- Additive measures only, unrounded: sums are rounded where they are reported.
select
    client_id,
    platform,
    account_id,
    campaign_id,
    campaign_name,
    day,
    month,
    currency,
    impressions,
    clicks,
    conversions,
    spend_micros,
    conversion_value_micros,
    spend,
    conversion_value,
    uah_per_unit,
    spend_uah,
    conversion_value_uah
from {{ ref('int_campaign_days_in_uah') }}
