FROM nginx:stable-trixie
RUN mkdir -p /var/spool/proxy && chown nginx:nginx /var/spool/proxy && rm -rf /etc/nginx/conf.d
COPY nginx.conf /etc/nginx/nginx.conf
COPY http.conf https.conf behind.conf site.conf start.sh /etc/nginx/proxy/
USER nginx
ENTRYPOINT ["sh", "/etc/nginx/proxy/start.sh"]
