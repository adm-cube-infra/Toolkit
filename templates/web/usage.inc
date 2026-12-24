location = /internal/personal-usage {
    allow @MGMT@;
    deny all;
    proxy_set_header Host $host;
    proxy_pass http://127.0.0.1:@PORT@;
}
