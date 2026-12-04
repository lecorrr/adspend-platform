{#
  What the billing run invoices: each client's spend per platform and month, with the last
  complete day the data covers. A month is billed once that day is far enough past its end,
  because the platforms revise recent days; adspend.core.billing decides how far.
#}
select
    client_id,
    platform,
    month,
    spend_uah,
    {{ days_before(as_of_date(), 1) }} as through_day
from {{ ref('client_platform_months') }}
