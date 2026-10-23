include $(TOPDIR)/rules.mk

PKG_NAME:=hello2
PKG_VERSION:=1.0
PKG_RELEASE:=1

PKG_BUILD_DIR:=$(BUILD_DIR)/$(PKG_NAME)

include $(INCLUDE_DIR)/package.mk

define Package/hello2
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=openwrt-build local feed example package
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
endef

define Build/Compile
endef

define Package/hello2/install
	$(INSTALL_DIR) $(1)/usr/bin
endef

$(eval $(call BuildPackage,hello2))
