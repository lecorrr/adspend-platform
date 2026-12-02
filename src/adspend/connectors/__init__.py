"""Adapters for the ad platforms' reporting APIs and the NBU exchange rates.

Each connector validates responses at the boundary and maps them to the landing contract,
CampaignDay. They talk HTTP only, so the same code runs against the real platforms, their
sandboxes and the local fake server.
"""
