"""M17 historical road survey intelligence: align repeated surveys of the same road, match defects / assets /
hazards conservatively across surveys, and describe what changed. Descriptive only: no deterioration forecasts.

The logic is I/O-free and works on :class:`margatlas.exports.collect.SurveyData` snapshots read from the database.
"""
