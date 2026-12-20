"""M16 GIS export (GeoJSON, KML, KMZ) and automated survey reports (HTML, PDF).

Every output is built from one :class:`~margatlas.exports.collect.SurveyData` snapshot read from the database, so
the exports and both report formats describe exactly the same records (checked by a fingerprint).
"""
