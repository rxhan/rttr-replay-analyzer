# RTTR renamed its methods from PascalCase to camelCase after ef9709b6. Applied to replay-stats for such revisions.
s/(\.|->)([A-Z])([A-Za-z0-9]*\()/\1\l\2\3/g
s/(\b[A-Za-z]+::)([A-Z])([A-Za-z0-9]*\()/\1\l\2\3/g
s/^(    (unsigned|bool|std::string|void) )(GetPlayerId|IsHost|FormatGFTime|SystemChat)\(/\1\l\3(/
s/MapPoint::Invalid\(/MapPoint::invalid(/g
