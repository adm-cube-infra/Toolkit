location ^~ /git/ {
    proxy_pass http://127.0.0.1:@PORT@;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
    client_max_body_size 256m;
}
