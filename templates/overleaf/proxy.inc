http2 on;
    @QUIC@
    location = /logo {
        alias @LOGO@;
        default_type image/png;
        add_header X-Content-Type-Options nosniff;
        @ALTSVC@
    }
    location ^~ /git/ {
        proxy_pass http://127.0.0.1:@PORT@;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        client_max_body_size 256m;
        @TIMEOUTS@
    }
    if ($cube_extra_path ~* "^/cube/refresh(/|$)") { return 404; }
    location ~* ^/cube/refresh(?:/|$) {
        allow @MGMT@;
        deny all;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_pass http://127.0.0.1:@PORT@;
    }
