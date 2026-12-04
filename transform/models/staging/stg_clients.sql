select
    client_id,
    client_name
from {{ source('landing', 'landing_client') }}
