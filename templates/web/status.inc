# Include in the Overleaf adapter TLS server.
location ~ "^/overleaf/(?:external/)?[0-9a-f-]{36}$" {
    access_log off;
    if ($request_method != GET) { return 405; }
    if ($http_authorization != "Bearer @TOKEN@") { return 401; }
    proxy_pass_request_headers off;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
    proxy_cache off;
    proxy_read_timeout 5s;
    add_header Cache-Control "no-store" always;
    add_header X-Cube-Policy $upstream_status always;
    proxy_pass http://unix:/var/lib/cube-edge-@SITE@/local/status.sock;
}

location ~ "^/slo/(check|logout)$" {
    access_log off;
    if ($request_method != POST) { return 405; }
    if ($http_authorization != "Bearer @TOKEN@") { return 401; }
    proxy_pass_request_headers off;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
    proxy_set_header Authorization $http_authorization;
    proxy_set_header X-Cube-Subject $http_x_cube_subject;
    proxy_set_header X-Cube-Session $http_x_cube_session;
    proxy_cache off;
    proxy_pass http://unix:/var/lib/cube-edge-@SITE@/local/slo.sock;
}
